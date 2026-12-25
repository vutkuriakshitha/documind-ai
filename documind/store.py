"""Persistent storage: SQLite for documents, chunks and embeddings."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import numpy as np

LOCAL = "local"  # workspace used by personal installs and the command line
SAMPLES = "samples"  # read-only library shared with every visitor

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    file_type TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    title TEXT,
    num_pages INTEGER,
    num_chunks INTEGER DEFAULT 0,
    stats TEXT DEFAULT '{}',
    status TEXT NOT NULL,
    error TEXT,
    warnings TEXT DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    workspace TEXT NOT NULL DEFAULT 'local'
);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    type TEXT NOT NULL,
    text TEXT NOT NULL,
    embed_text TEXT NOT NULL,
    page INTEGER,
    section TEXT,
    metadata TEXT DEFAULT '{}',
    figure_path TEXT,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
CREATE TABLE IF NOT EXISTS hidden (workspace TEXT NOT NULL, doc_id TEXT NOT NULL, PRIMARY KEY (workspace, doc_id));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


@dataclass
class ChunkRecord:
    id: str
    doc_id: str
    idx: int
    type: str
    text: str
    embed_text: str
    page: int | None
    section: str | None
    metadata: dict
    figure_path: str | None


def new_id() -> str:
    return uuid.uuid4().hex[:16]


class Store:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA)
        columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(documents)")}
        if "workspace" not in columns:  # databases created before workspaces existed
            self._conn.execute("ALTER TABLE documents ADD COLUMN workspace TEXT NOT NULL DEFAULT 'local'")
        self._conn.commit()
        self.version = 0  # bumped on every change to the searchable chunk set

    @contextmanager
    def tx(self):
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ---- meta ----
    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ---- documents ----
    def add_document(self, *, filename: str, file_type: str, stored_path: str, sha256: str, size_bytes: int,
                     workspace: str = LOCAL) -> dict:
        now = time.time()
        doc_id = new_id()
        with self.tx() as c:
            c.execute(
                "INSERT INTO documents(id, filename, file_type, stored_path, sha256, size_bytes, status, created_at, updated_at, workspace)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (doc_id, filename, file_type, stored_path, sha256, size_bytes, "queued", now, now, workspace),
            )
        return self.get_document(doc_id)

    def update_document(self, doc_id: str, **fields) -> None:
        if not fields:
            return
        for k in ("stats", "warnings"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k])
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE documents SET {cols} WHERE id=?", (*fields.values(), doc_id))
        if "status" in fields:
            self.version += 1

    @staticmethod
    def _doc_row(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["stats"] = json.loads(d.get("stats") or "{}")
        d["warnings"] = json.loads(d.get("warnings") or "[]")
        return d

    def get_document(self, doc_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
        return self._doc_row(row) if row else None

    def find_by_hash(self, sha256: str, workspace: str = LOCAL) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM documents WHERE sha256=? AND workspace=? AND status != 'failed' ORDER BY created_at LIMIT 1",
                (sha256, workspace),
            ).fetchone()
        return self._doc_row(row) if row else None

    def list_documents(self) -> list[dict]:
        """Every document in every workspace, newest first."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM documents ORDER BY created_at DESC, rowid DESC").fetchall()
        return [self._doc_row(r) for r in rows]

    def visible_documents(self, workspace: str) -> list[dict]:
        """A workspace's own documents, then the samples it hasn't removed."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM documents WHERE workspace=? OR (workspace=? AND id NOT IN (SELECT doc_id FROM hidden WHERE workspace=?))"
                " ORDER BY workspace=?, created_at DESC, rowid DESC",
                (workspace, SAMPLES, workspace, SAMPLES),
            ).fetchall()
        return [self._doc_row(r) for r in rows]

    def hide_document(self, workspace: str, doc_id: str) -> None:
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO hidden(workspace, doc_id) VALUES(?, ?)", (workspace, doc_id))

    def unhide_documents(self, workspace: str) -> int:
        with self.tx() as c:
            return c.execute("DELETE FROM hidden WHERE workspace=?", (workspace,)).rowcount

    def hidden_count(self, workspace: str) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM hidden h JOIN documents d ON d.id = h.doc_id WHERE h.workspace=?", (workspace,)).fetchone()[0]

    def delete_document(self, doc_id: str) -> dict | None:
        doc = self.get_document(doc_id)
        if doc is None:
            return None
        with self.tx() as c:
            c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            c.execute("DELETE FROM hidden WHERE doc_id=?", (doc_id,))
            c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        self.version += 1
        return doc

    # ---- chunks ----
    def replace_chunks(self, doc_id: str, rows: list[dict], embeddings: np.ndarray) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            c.executemany(
                "INSERT INTO chunks(id, doc_id, idx, type, text, embed_text, page, section, metadata, figure_path, embedding)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [(r["id"], doc_id, i, r["type"], r["text"], r["embed_text"], r.get("page"), r.get("section"),
                  json.dumps(r.get("metadata") or {}), r.get("figure_path"), embeddings[i].astype(np.float32).tobytes())
                 for i, r in enumerate(rows)],
            )
        self.version += 1

    @staticmethod
    def _chunk_row(row: sqlite3.Row) -> ChunkRecord:
        return ChunkRecord(
            id=row["id"], doc_id=row["doc_id"], idx=row["idx"], type=row["type"], text=row["text"],
            embed_text=row["embed_text"], page=row["page"], section=row["section"],
            metadata=json.loads(row["metadata"] or "{}"), figure_path=row["figure_path"],
        )

    def get_chunks(self, doc_id: str) -> list[ChunkRecord]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM chunks WHERE doc_id=? ORDER BY idx", (doc_id,)).fetchall()
        return [self._chunk_row(r) for r in rows]

    def get_chunk(self, chunk_id: str) -> ChunkRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM chunks WHERE id=?", (chunk_id,)).fetchone()
        return self._chunk_row(row) if row else None

    def searchable_chunks(self) -> tuple[list[ChunkRecord], list[bytes | None]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.* FROM chunks c JOIN documents d ON d.id = c.doc_id WHERE d.status='ready' ORDER BY c.doc_id, c.idx"
            ).fetchall()
        return [self._chunk_row(r) for r in rows], [r["embedding"] for r in rows]

    def save_embeddings(self, ids: list[str], embeddings: np.ndarray) -> None:
        with self.tx() as c:
            c.executemany("UPDATE chunks SET embedding=? WHERE id=?",
                          [(embeddings[i].astype(np.float32).tobytes(), cid) for i, cid in enumerate(ids)])

    def clear_embeddings(self) -> None:
        with self.tx() as c:
            c.execute("UPDATE chunks SET embedding=NULL")

    def close(self) -> None:
        with self._lock:
            self._conn.close()
