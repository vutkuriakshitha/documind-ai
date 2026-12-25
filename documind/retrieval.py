"""Hybrid retrieval: dense vector search + BM25 keyword search, fused with Reciprocal Rank
Fusion, then diversified with Maximal Marginal Relevance (MMR)."""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field

import numpy as np
from rank_bm25 import BM25Okapi

from .embeddings import Embedder
from .store import ChunkRecord, Store

log = logging.getLogger(__name__)

STOPWORDS = set(
    "a an and are as at be but by for from has have how i in is it its of on or that the this to was were what "
    "when where which who why will with does do did can could should would there their them they you your we our "
    "about into than then so if not no".split()
)
_TOKEN = re.compile(r"[a-z0-9]+(?:[.%-][a-z0-9]+)*%?")


_IRREGULAR = dict(pair.split(":") for pair in (
    "lost:lose losing:lose taught:teach grew:grow grown:grow fell:fall fallen:fall rose:rise risen:rise paid:pay spent:spend "
    "sold:sell bought:buy made:make found:find led:lead began:begin begun:begin wrote:write written:write took:take taken:take "
    "gave:give given:give ran:run held:hold children:child men:man women:woman people:person analyses:analysis").split())


def stem(token: str) -> str:
    """Light, consistent suffix stripping so 'passwords'/'password', 'studies'/'study' and
    'reported'/'reporting'/'report' match in keyword search."""
    if token in _IRREGULAR:
        return _IRREGULAR[token]
    if len(token) <= 4 or not token.isalpha():
        return token
    if token.endswith("ies") and len(token) > 5:
        return token[:-3] + "y"
    if token.endswith("sses"):
        return token[:-2]
    if token.endswith("ing") and len(token) > 6:
        return token[:-3]
    if token.endswith("ed") and len(token) > 5 and not token.endswith("eed"):
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    return [stem(t) for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS]


@dataclass
class RetrievedChunk:
    chunk: ChunkRecord
    score: float  # final fused score (0..1, relative)
    dense_score: float  # cosine similarity
    bm25_score: float  # normalised BM25 (0..1)
    dense_rank: int | None
    bm25_rank: int | None
    matched_terms: list[str] = field(default_factory=list)

    def explain(self) -> dict:
        return {
            "fused_score": round(self.score, 4),
            "semantic_similarity": round(self.dense_score, 4),
            "keyword_score": round(self.bm25_score, 4),
            "semantic_rank": self.dense_rank,
            "keyword_rank": self.bm25_rank,
            "matched_terms": self.matched_terms,
        }


class HybridIndex:
    """In-memory index rebuilt from the store whenever the chunk set changes."""

    def __init__(self, store: Store, embedder: Embedder):
        self.store = store
        self.embedder = embedder
        self._lock = threading.RLock()
        self._version = -1
        self.chunks: list[ChunkRecord] = []
        self.matrix = np.zeros((0, embedder.dimensions), dtype=np.float32)
        self.bm25: BM25Okapi | None = None
        self._doc_ids = np.array([], dtype=str)
        self._tokens: list[list[str]] = []

    def invalidate(self) -> None:
        with self._lock:
            self._version = -1

    def ensure_fresh(self) -> None:
        with self._lock:
            if self._version == self.store.version:
                return
            self._rebuild()
            self._version = self.store.version

    def _rebuild(self) -> None:
        # Vectors stored by a different embedding model are not comparable, so compute them again.
        if self.store.get_meta("embedder") != self.embedder.name:
            self.store.clear_embeddings()
            self.store.set_meta("embedder", self.embedder.name)
        self.chunks, blobs = self.store.searchable_chunks()
        missing = [i for i, b in enumerate(blobs) if b is None]
        if missing:
            vectors = self.embedder.embed([self.chunks[i].embed_text for i in missing])
            self.store.save_embeddings([self.chunks[i].id for i in missing], vectors)
            for i, v in zip(missing, vectors):
                blobs[i] = v.tobytes()
        self.matrix = np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(len(blobs), self.embedder.dimensions)
        self._doc_ids = np.array([c.doc_id for c in self.chunks])
        self._tokens = [tokenize(c.text + " " + (c.section or "")) for c in self.chunks]
        self.bm25 = BM25Okapi(self._tokens) if any(self._tokens) else None
        log.info("Index rebuilt: %d chunks", len(self.chunks))

    def search(self, query: str, top_k: int = 6, doc_ids: list[str] | None = None, candidate_pool: int = 30,
               mmr_lambda: float = 0.7, min_relevance: float = 0.0) -> list[RetrievedChunk]:
        self.ensure_fresh()
        with self._lock:
            if not self.chunks:
                return []
            allowed = np.ones(len(self.chunks), dtype=bool)
            if doc_ids is not None:  # an empty list means no documents, not all of them
                allowed = np.isin(self._doc_ids, list(doc_ids))
                if not allowed.any():
                    return []

            dense = np.where(allowed, self.matrix @ self.embedder.embed([query])[0], -np.inf)

            q_tokens = tokenize(query)
            if self.bm25 is not None and q_tokens:
                bm = np.asarray(self.bm25.get_scores(q_tokens), dtype=np.float64)
            else:
                bm = np.zeros(len(self.chunks))
            bm = np.where(allowed, bm, -np.inf)

            n_allowed = int(allowed.sum())
            pool = min(candidate_pool, n_allowed)
            dense_order = [i for i in np.argsort(-dense)[:pool] if np.isfinite(dense[i])]
            bm_order = [i for i in np.argsort(-bm)[:pool] if np.isfinite(bm[i]) and bm[i] > 0]
            dense_rank = {i: r + 1 for r, i in enumerate(dense_order)}
            bm_rank = {i: r + 1 for r, i in enumerate(bm_order)}

            # Reciprocal Rank Fusion (k=60), weighted slightly towards semantic similarity.
            k = 60
            fused: dict[int, float] = {}
            for i, r in dense_rank.items():
                fused[i] = fused.get(i, 0.0) + 1.0 / (k + r)
            for i, r in bm_rank.items():
                fused[i] = fused.get(i, 0.0) + 0.8 / (k + r)
            if not fused:
                return []
            max_fused = 1.0 / (k + 1) + 0.8 / (k + 1)
            bm_max = max((bm[i] for i in bm_order), default=0.0) or 1.0

            candidates = sorted(fused, key=lambda i: -fused[i])

            # Relevance gate: RRF gives every candidate some score, so drop chunks that are neither
            # keyword matches nor reasonably close to the best semantic match.
            top_dense = float(dense[dense_order[0]]) if dense_order else 0.0
            floor = max(min_relevance, self.embedder.relevance_floor)

            q_set = set(q_tokens)

            def relevant(i: int) -> bool:
                d = float(dense[i])
                if d >= floor and d >= 0.6 * top_dense:
                    return True
                # A keyword match also counts, unless it is one stray word in an unrelated passage.
                shared = len(q_set.intersection(self._tokens[i])) / max(len(q_set), 1)
                return i in bm_rank and bm[i] / bm_max >= 0.2 and (d >= 0.5 * floor or shared >= 0.5)

            candidates = [i for i in candidates if relevant(i)]
            selected = self._mmr(candidates, fused, top_k, mmr_lambda)

            selected.sort(key=lambda i: -fused[i])  # MMR picks the set; present it by relevance
            results = []
            for i in selected:
                d = float(dense[i]) if np.isfinite(dense[i]) else 0.0
                results.append(RetrievedChunk(
                    chunk=self.chunks[i],
                    score=fused[i] / max_fused,
                    dense_score=d,
                    bm25_score=float(bm[i] / bm_max) if i in bm_rank else 0.0,
                    dense_rank=dense_rank.get(i),
                    bm25_rank=bm_rank.get(i),
                    matched_terms=sorted(q_set.intersection(self._tokens[i])),
                ))
            return results

    def representative(self, doc_ids: list[str], k: int) -> list[RetrievedChunk]:
        """Passages that best cover the given documents, in reading order. Used for summaries."""
        self.ensure_fresh()
        with self._lock:
            groups = [np.flatnonzero(self._doc_ids == d) for d in doc_ids]
            groups = [g for g in groups if len(g)]
            per_doc = k if len(groups) == 1 else 1
            chosen: list[tuple[int, float]] = []
            for members in groups[:8]:
                # Prefer running text: title pages, stubs and charts say little on their own.
                full = [i for i in members if self.chunks[i].type in ("text", "ocr") and len(self.chunks[i].text.split()) >= 22]
                members = np.array(full) if len(full) >= per_doc else members
                vectors = self.matrix[members]
                centre = vectors.mean(axis=0)
                closeness = vectors @ (centre / max(np.linalg.norm(centre), 1e-9))
                relevance = {int(i): float(c) for i, c in zip(members, closeness)}
                picked = self._mmr(sorted(relevance, key=lambda i: -relevance[i]), relevance, per_doc, 0.6)
                chosen.extend((i, relevance[i]) for i in sorted(picked))
            return [RetrievedChunk(self.chunks[i], score, score, 0.0, rank, None) for rank, (i, score) in enumerate(chosen, start=1)]

    def _mmr(self, candidates: list[int], relevance: dict[int, float], top_k: int, lam: float) -> list[int]:
        if not candidates:
            return []
        if len(candidates) <= 1:
            return candidates[:top_k]
        rel = np.array([relevance[i] for i in candidates])
        rel = rel / rel.max()
        vecs = self.matrix[candidates]
        sim = vecs @ vecs.T
        chosen: list[int] = []
        remaining = list(range(len(candidates)))
        while remaining and len(chosen) < top_k:
            if not chosen:
                best = remaining[0]
            else:
                redundancy = sim[np.ix_(remaining, chosen)].max(axis=1)
                scores = lam * rel[remaining] - (1 - lam) * redundancy
                best = remaining[int(np.argmax(scores))]
            chosen.append(best)
            remaining.remove(best)
        return [candidates[i] for i in chosen]
