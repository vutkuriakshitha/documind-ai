"""Hybrid retrieval: vector search and BM25 keyword search, fused with Reciprocal Rank Fusion,
then diversified with Maximal Marginal Relevance (MMR).

Two searchers find candidates. `PostgresSearch` runs inside the database, with pgvector for the
vectors, so web servers hold no index and any number of them can run side by side. `MemorySearch`
keeps documents in memory; it serves the bundled samples and installs that use SQLite. Everything
after that, from fusion to the relevance check, is shared.
"""

from __future__ import annotations

import math
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass, field

import numpy as np

from .db import Database
from .embeddings import Embedder
from .store import CHUNK_COLUMNS, ChunkRecord, Store, vector_text
from .words import stem, tokenize

__all__ = ["HybridSearch", "MemorySearch", "PostgresSearch", "RetrievedChunk", "stem", "tokenize"]

K1, B = 1.5, 0.75  # the usual BM25 constants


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


@dataclass(slots=True)
class Hit:
    """A passage that one of the searchers found."""

    chunk: ChunkRecord
    vector: np.ndarray
    dense: float
    bm25: float = 0.0


@dataclass
class Corpus:
    """What BM25 needs to know about the passages being searched."""

    passages: int = 0
    words: int = 0
    containing: Counter = field(default_factory=Counter)  # term -> number of passages with it

    def __add__(self, other: Corpus) -> Corpus:
        return Corpus(self.passages + other.passages, self.words + other.words, self.containing + other.containing)

    @property
    def average_length(self) -> float:
        return max(self.words / self.passages, 1.0) if self.passages else 1.0

    def rarity(self, term: str) -> float:
        n = self.containing[term]
        return math.log(1 + (self.passages - n + 0.5) / (n + 0.5))


# ------------------------------------------------------------------ in memory
@dataclass(slots=True)
class _Indexed:
    chunks: list[ChunkRecord]
    vectors: np.ndarray
    counts: list[Counter]
    lengths: np.ndarray


class MemorySearch:
    def __init__(self, store: Store, max_documents: int = 500):
        self.store, self.max_documents = store, max_documents
        self._documents: OrderedDict[tuple, _Indexed] = OrderedDict()  # least recently used first
        self._lock = threading.RLock()

    def _load(self, docs: list[dict]) -> list[_Indexed]:
        out = []
        for d in docs:
            key = (d["id"], d["indexed_at"])
            with self._lock:
                entry = self._documents.get(key)
                if entry is None:
                    chunks, vectors = self.store.passages_with_vectors(d["id"])
                    counts = [Counter(tokenize(f"{c.text} {c.section or ''}")) for c in chunks]
                    entry = _Indexed(chunks, vectors, counts, np.array([sum(c.values()) for c in counts], dtype=float))
                    for old in [k for k in self._documents if k[0] == d["id"]]:
                        del self._documents[old]
                    self._documents[key] = entry
                    while len(self._documents) > self.max_documents:
                        self._documents.popitem(last=False)
                self._documents.move_to_end(key)
            if entry.chunks:
                out.append(entry)
        return out

    def corpus(self, docs: list[dict], terms: list[str]) -> Corpus:
        entries = self._load(docs)
        return Corpus(sum(len(e.chunks) for e in entries), int(sum(e.lengths.sum() for e in entries)),
                      Counter({t: n for t in terms if (n := sum(t in c for e in entries for c in e.counts))}))

    def candidates(self, docs: list[dict], query: np.ndarray, terms: list[str], corpus: Corpus, limit: int) -> list[Hit]:
        hits: list[Hit] = []
        rarity = {t: corpus.rarity(t) for t in terms}
        for e in self._load(docs):
            dense = e.vectors @ query
            for i, chunk in enumerate(e.chunks):
                weight = K1 * (1 - B + B * e.lengths[i] / corpus.average_length)
                bm25 = sum(rarity[t] * n * (K1 + 1) / (n + weight) for t in terms if (n := e.counts[i].get(t)))
                hits.append(Hit(chunk, e.vectors[i], float(dense[i]), float(bm25)))
        if len(hits) <= 2 * limit:
            return hits
        by_dense = sorted(hits, key=lambda h: -h.dense)[:limit]
        by_words = sorted((h for h in hits if h.bm25 > 0), key=lambda h: -h.bm25)[:limit]
        return list({h.chunk.id: h for h in by_dense + by_words}.values())

    def central(self, doc: dict, limit: int) -> list[Hit]:
        """The passages closest to the middle of a document's meaning."""
        entry = next(iter(self._load([doc])), None)
        if entry is None:
            return []
        centre = entry.vectors.mean(axis=0)
        closeness = entry.vectors @ (centre / max(np.linalg.norm(centre), 1e-9))
        hits = [Hit(c, v, float(x)) for c, v, x in zip(entry.chunks, entry.vectors, closeness)]
        return sorted(hits, key=lambda h: (not _is_prose(h.chunk), -h.dense))[:limit]


def _is_prose(chunk: ChunkRecord) -> bool:
    """Running text: title pages, stubs and charts say little on their own."""
    return chunk.type in ("text", "ocr") and len(chunk.text.split()) >= 22


# ------------------------------------------------------------------ in PostgreSQL
class PostgresSearch:
    """Every query is limited to one workspace's documents first, so PostgreSQL compares the vectors
    of a few thousand passages at most. At that size an exact comparison is fast and misses nothing,
    which an approximate index such as HNSW can't promise."""

    def __init__(self, db: Database):
        self.db = db

    def corpus(self, docs: list[dict], terms: list[str]) -> Corpus:
        if not docs:
            return Corpus()
        counts = "".join(f", COUNT(*) FILTER (WHERE words @> ARRAY[?]) AS t{i}" for i in range(len(terms)))
        row = self.db.one(f"SELECT COUNT(*) AS n, COALESCE(SUM(length), 0) AS length{counts} FROM chunks WHERE doc_id = ANY(?)",
                          (*terms, [d["id"] for d in docs]))
        return Corpus(int(row["n"]), int(row["length"]), Counter({t: row[f"t{i}"] for i, t in enumerate(terms) if row[f"t{i}"]}))

    def candidates(self, docs: list[dict], query: np.ndarray, terms: list[str], corpus: Corpus, limit: int) -> list[Hit]:
        if not docs:
            return []
        # BM25, with the word statistics that `corpus` gathered. `q` lists the question's words and how rare each is.
        rows = self.db.all(
            f"""
            WITH scope AS (
                SELECT id, embedding, 1 - (embedding <=> CAST(? AS vector)) AS dense, words, length FROM chunks WHERE doc_id = ANY(?)
            ), scored AS (
                SELECT s.id, s.dense, COALESCE((
                    SELECT SUM(q.rarity * f.n * (CAST(? AS float8) + 1) / (f.n + CAST(? AS float8) * (1 - CAST(? AS float8) + CAST(? AS float8) * s.length / CAST(? AS float8))))
                    FROM unnest(CAST(? AS text[]), CAST(? AS float8[])) AS q(word, rarity)
                    CROSS JOIN LATERAL (SELECT cardinality(array_positions(s.words, q.word)) AS n) f
                    WHERE f.n > 0
                ), 0) AS bm25
                FROM scope s
            ), ranked AS (
                SELECT *, ROW_NUMBER() OVER (ORDER BY dense DESC) AS dense_rank, ROW_NUMBER() OVER (ORDER BY bm25 DESC) AS word_rank FROM scored
            )
            SELECT {", ".join("c." + name for name in CHUNK_COLUMNS.split(", "))}, r.dense, r.bm25, vector_send(c.embedding) AS vector
            FROM ranked r JOIN chunks c ON c.id = r.id
            WHERE r.dense_rank <= ? OR (r.word_rank <= ? AND r.bm25 > 0)
            """,
            (vector_text(query), [d["id"] for d in docs], K1, K1, B, B, corpus.average_length, terms, [corpus.rarity(t) for t in terms], limit, limit))
        return [Hit(Store._chunk(r), _read_vector(r["vector"]), float(r["dense"]), float(r["bm25"])) for r in rows]

    def central(self, doc: dict, limit: int) -> list[Hit]:
        rows = self.db.all(
            f"""
            WITH middle AS (SELECT AVG(embedding) AS centre FROM chunks WHERE doc_id = ?)
            SELECT {CHUNK_COLUMNS}, 1 - (embedding <=> centre) AS dense, vector_send(embedding) AS vector,
                (type IN ('text', 'ocr') AND cardinality(regexp_split_to_array(btrim(text), '\\s+')) >= 22) AS prose
            FROM chunks, middle WHERE doc_id = ? ORDER BY prose DESC, dense DESC LIMIT ?
            """, (doc["id"], doc["id"], limit))
        return [Hit(Store._chunk(r), _read_vector(r["vector"]), float(r["dense"])) for r in rows]


def _read_vector(sent: bytes) -> np.ndarray:
    """pgvector's binary format: two 16-bit numbers, then big-endian floats."""
    return np.frombuffer(bytes(sent), dtype=">f4", offset=4).astype(np.float32)


# ------------------------------------------------------------------ fusion
class HybridSearch:
    """Searches the bundled samples and a workspace's own documents as one library."""

    def __init__(self, embedder: Embedder, samples: MemorySearch, own: MemorySearch | PostgresSearch):
        self.embedder, self.samples, self.own = embedder, samples, own

    def _sides(self, docs: list[dict]):
        shared = [d for d in docs if d.get("sample")]
        own = [d for d in docs if not d.get("sample")]
        return [(searcher, part) for searcher, part in ((self.samples, shared), (self.own, own)) if part]

    def search(self, query: str, docs: list[dict], top_k: int = 6, candidate_pool: int = 30, mmr_lambda: float = 0.7,
               min_relevance: float = 0.0, closest: bool = False) -> list[RetrievedChunk]:
        """`closest` returns the nearest passages even when none is clearly relevant."""
        sides = self._sides(docs)
        if not sides:
            return []
        terms = list(dict.fromkeys(tokenize(query)))
        vector = self.embedder.embed([query])[0]
        corpus = sum((searcher.corpus(part, terms) for searcher, part in sides), Corpus())
        hits = [h for searcher, part in sides for h in searcher.candidates(part, vector, terms, corpus, candidate_pool)]
        if not hits:
            return []

        by_dense = sorted(range(len(hits)), key=lambda i: -hits[i].dense)[:candidate_pool]
        by_words = sorted((i for i in range(len(hits)) if hits[i].bm25 > 0), key=lambda i: -hits[i].bm25)[:candidate_pool]
        dense_rank = {i: r for r, i in enumerate(by_dense, start=1)}
        word_rank = {i: r for r, i in enumerate(by_words, start=1)}

        # Reciprocal Rank Fusion (k=60), weighted slightly towards semantic similarity.
        k = 60
        fused = {i: (1.0 / (k + dense_rank[i]) if i in dense_rank else 0.0) + (0.8 / (k + word_rank[i]) if i in word_rank else 0.0)
                 for i in dense_rank.keys() | word_rank.keys()}
        best_possible = 1.8 / (k + 1)
        best_words = hits[by_words[0]].bm25 if by_words else 1.0
        best_dense = hits[by_dense[0]].dense
        matched = {i: sorted(set(terms).intersection(tokenize(f"{hits[i].chunk.text} {hits[i].chunk.section or ''}"))) for i in fused}

        # Relevance gate: fusion gives every candidate some score, so drop passages that are neither
        # keyword matches nor reasonably close to the best semantic match.
        floor = max(min_relevance, self.embedder.relevance_floor)

        def relevant(i: int) -> bool:
            if closest:
                return True
            dense = hits[i].dense
            if dense >= floor and dense >= 0.6 * best_dense:
                return True
            # A keyword match also counts, unless it is one stray word in an unrelated passage.
            return i in word_rank and hits[i].bm25 / best_words >= 0.2 and (dense >= 0.5 * floor or len(matched[i]) / max(len(terms), 1) >= 0.5)

        order = sorted((i for i in fused if relevant(i)), key=lambda i: (-fused[i], hits[i].chunk.id))
        chosen = sorted(_diverse(order, fused, hits, top_k, mmr_lambda), key=lambda i: -fused[i])  # MMR picks the set; present it by relevance
        return [RetrievedChunk(hits[i].chunk, fused[i] / best_possible, hits[i].dense, hits[i].bm25 / best_words if i in word_rank else 0.0,
                               dense_rank.get(i), word_rank.get(i), matched[i]) for i in chosen]

    def representative(self, docs: list[dict], k: int) -> list[RetrievedChunk]:
        """Passages that best cover the given documents, in reading order. Used for summaries."""
        out: list[RetrievedChunk] = []
        per_doc = k if len(docs) == 1 else 1
        for doc in docs[:8]:
            hits = (self.samples if doc.get("sample") else self.own).central(doc, 30)
            prose = [h for h in hits if _is_prose(h.chunk)]
            hits = prose if len(prose) >= per_doc else hits
            closeness = {i: h.dense for i, h in enumerate(hits)}
            picked = _diverse(sorted(closeness, key=lambda i: -closeness[i]), closeness, hits, per_doc, 0.6)
            out.extend(RetrievedChunk(hits[i].chunk, closeness[i], closeness[i], 0.0, len(out) + 1, None)
                       for i in sorted(picked, key=lambda i: hits[i].chunk.idx))
        return out


def _diverse(order: list[int], relevance: dict[int, float], hits: list[Hit], top_k: int, balance: float) -> list[int]:
    """Maximal Marginal Relevance: prefer passages that add something to those already chosen."""
    if len(order) <= 1:
        return order[:top_k]
    scores = np.array([relevance[i] for i in order])
    scores = scores / scores.max()
    vectors = np.stack([hits[i].vector for i in order])
    similar = vectors @ vectors.T
    chosen, remaining = [0], list(range(1, len(order)))
    while remaining and len(chosen) < top_k:
        repeated = similar[np.ix_(remaining, chosen)].max(axis=1)
        best = remaining[int(np.argmax(balance * scores[remaining] - (1 - balance) * repeated))]
        chosen.append(best)
        remaining.remove(best)
    return [order[i] for i in chosen]
