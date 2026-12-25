"""Sentence embeddings with all-MiniLM-L6-v2 (384 dimensions), run locally through ONNX Runtime.

The weights are quantised to 8 bits (23 MB) and ship with the package, so semantic search works
offline and on small machines, with nothing to download.
"""

from __future__ import annotations

import threading
from functools import lru_cache
from pathlib import Path

import numpy as np

MAX_TOKENS = 256
BATCH_SIZE = 8
RECENT = 3000  # short texts whose vectors are kept, about 6 MB


class Embedder:
    name = "minilm-l6-v2-int8"
    dimensions = 384
    relevance_floor = 0.27  # cosine similarity below which a passage is treated as unrelated

    def __init__(self, model_dir: Path, threads: int = 0):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        options = ort.SessionOptions()
        options.enable_cpu_mem_arena = False  # keeps memory flat between batches
        options.inter_op_num_threads = 1
        if threads:
            options.intra_op_num_threads = threads
        self._session = ort.InferenceSession(str(model_dir / "model.onnx"), options, providers=["CPUExecutionProvider"])
        self._tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self._tokenizer.enable_truncation(MAX_TOKENS)
        self._tokenizer.enable_padding()
        self._lock = threading.Lock()
        self._recent: dict[str, np.ndarray] = {}  # sentences are often compared again: in follow-ups, tools and citations

    def embed(self, texts: list[str]) -> np.ndarray:
        """Unit-length vectors, one row per text."""
        out = np.zeros((len(texts), self.dimensions), dtype=np.float32)
        new = []
        for i, text in enumerate(texts):
            known = self._recent.get(text)
            if known is None:
                new.append(i)
            else:
                out[i] = known
        # Similar lengths are batched together to avoid padding short texts.
        new.sort(key=lambda i: len(texts[i]))
        for start in range(0, len(new), BATCH_SIZE):
            batch = new[start : start + BATCH_SIZE]
            out[batch] = self._run([texts[i] for i in batch])
        if len(self._recent) > RECENT:
            self._recent = {}
        for i in new:
            if len(texts[i]) < 400:
                self._recent[texts[i]] = out[i].copy()
        return out

    def _run(self, texts: list[str]) -> np.ndarray:
        with self._lock:
            encoded = self._tokenizer.encode_batch(texts)
            ids = np.array([e.ids for e in encoded], dtype=np.int64)
            mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            hidden = self._session.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)})[0]
        weights = mask[..., None].astype(np.float32)
        pooled = (hidden * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1e-9)
        return pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9)


@lru_cache(maxsize=2)
def get_embedder(model_dir: Path, threads: int = 0) -> Embedder:
    """Return a shared embedder, loading the model on first use."""
    return Embedder(Path(model_dir), threads)
