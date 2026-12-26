"""Documents, their passages and embeddings."""

from __future__ import annotations

import json
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .db import Database, Session, connect
from .words import tokenize

LOCAL = "local"  # workspace used by personal installs and the command line
SAMPLES = "samples"  # read-only library shared with every visitor

LEASE = 300  # seconds a server may go without reporting progress before another one takes over its document
MAX_ATTEMPTS = 3
PASSAGE_BYTES = 4096

CHUNK_COLUMNS = "id, doc_id, idx, type, text, page, section, metadata, figure_path"
SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_type TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes BIGINT NOT NULL,
    title TEXT,
    num_pages INTEGER,
    num_chunks INTEGER NOT NULL DEFAULT 0,
    stats TEXT NOT NULL DEFAULT '{}',
    warnings TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'queued',
    progress {real} NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_until {real} NOT NULL DEFAULT 0,
    embedder TEXT,
    indexed_at {real},
    collection_id TEXT,
    created_at {real} NOT NULL,
    updated_at {real} NOT NULL
);
CREATE INDEX IF NOT EXISTS documents_by_workspace ON documents(workspace, created_at);
CREATE INDEX IF NOT EXISTS documents_waiting ON documents(status, created_at);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    type TEXT NOT NULL,
    text TEXT NOT NULL,
    page INTEGER,
    section TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    figure_path TEXT,
    words {words},
    length INTEGER NOT NULL DEFAULT 0,
    embedding {vector} NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_by_document ON chunks(doc_id, idx);
CREATE TABLE IF NOT EXISTS hidden (
    workspace TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    created_at {real} NOT NULL,
    PRIMARY KEY (workspace, doc_id)
);
CREATE TABLE IF NOT EXISTS collections (
    id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at {real} NOT NULL
);
CREATE INDEX IF NOT EXISTS collections_by_workspace ON collections(workspace, created_at);
"""


@dataclass(slots=True)
class ChunkRecord:
    id: str
    doc_id: str
    idx: int
    type: str
    text: str
    page: int | None
    section: str | None
    metadata: dict
    figure_path: str | None


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def vector_text(vector: np.ndarray) -> str:
    """The way pgvector reads a vector."""
    return "[" + ",".join(f"{x:.7g}" for x in vector.tolist()) + "]"


def _clean(text: str | None) -> str | None:
    """PostgreSQL can't store NUL characters or half of a surrogate pair, and damaged files contain both."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode() if text else text


class Store:
    def __init__(self, db: Database | Path | str):
        self.db = db if isinstance(db, Database) else connect(db)
        self._upgrade_from_v2()
        self.db.create(SCHEMA)

    def _upgrade_from_v2(self) -> None:
        """Version 2 had fewer columns and kept samples next to the user's files. Its files are read again."""
        have = self.db.columns("documents")
        if not have or "indexed_at" in have:
            return
        with self.db.tx() as t:
            t.run("DROP TABLE chunks")
            t.run("DROP TABLE IF EXISTS hidden")
            for column in ("workspace TEXT NOT NULL DEFAULT 'local'", "stage TEXT NOT NULL DEFAULT 'queued'", "progress REAL NOT NULL DEFAULT 0",
                           "detail TEXT NOT NULL DEFAULT ''", "attempts INTEGER NOT NULL DEFAULT 0", "lease_until REAL NOT NULL DEFAULT 0",
                           "embedder TEXT", "indexed_at REAL", "collection_id TEXT"):
                if column.split()[0] not in have:
                    t.run(f"ALTER TABLE documents ADD COLUMN {column}")
            t.run("DELETE FROM documents WHERE workspace=?", (SAMPLES,))
            t.run("UPDATE documents SET status='queued'")

    # ------------------------------------------------------------------ documents
    def add_document(self, *, filename: str, file_type: str, stored_path: str, sha256: str, size_bytes: int,
                     workspace: str = LOCAL, doc_id: str | None = None, collection_id: str | None = None) -> dict:
        now, doc_id = time.time(), doc_id or new_id()
        self.db.run(
            "INSERT INTO documents(id, workspace, filename, file_type, stored_path, sha256, size_bytes, status, collection_id, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, workspace, _clean(filename), file_type, stored_path, sha256, size_bytes, "queued", collection_id, now, now))
        return self.get_document(doc_id)

    @staticmethod
    def _update(t: Session, doc_id: str, fields: dict) -> int:
        fields = {k: json.dumps(v) if k in ("stats", "warnings") else _clean(v) if isinstance(v, str) else v for k, v in fields.items()}
        fields["updated_at"] = time.time()
        columns = ", ".join(f"{k}=?" for k in fields)
        return t.run(f"UPDATE documents SET {columns} WHERE id=?", (*fields.values(), doc_id))

    def update_document(self, doc_id: str, **fields) -> None:
        with self.db.tx() as t:
            self._update(t, doc_id, fields)

    def report_progress(self, doc_id: str, stage: str, progress: float, detail: str) -> bool:
        """Also renews the lease. False when the document was deleted or sent back to the queue."""
        return bool(self.db.run("UPDATE documents SET stage=?, progress=?, detail=?, lease_until=? WHERE id=? AND status='processing'",
                                (stage, progress, detail, time.time() + LEASE, doc_id)))

    @staticmethod
    def _document(row: dict) -> dict:
        row["stats"], row["warnings"] = json.loads(row["stats"] or "{}"), json.loads(row["warnings"] or "[]")
        if row["status"] in ("ready", "failed"):
            row.update(stage=row["status"], progress=1.0, detail="")
        return row

    def get_document(self, doc_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM documents WHERE id=?", (doc_id,))
        return self._document(row) if row else None

    def find_by_hash(self, sha256: str, workspace: str = LOCAL) -> dict | None:
        row = self.db.one("SELECT * FROM documents WHERE sha256=? AND workspace=? AND status != 'failed' ORDER BY created_at LIMIT 1", (sha256, workspace))
        return self._document(row) if row else None

    def list_documents(self, workspace: str | None = None) -> list[dict]:
        """A workspace's documents, or every document, newest first."""
        where, params = ("WHERE workspace=?", (workspace,)) if workspace else ("", ())
        return [self._document(r) for r in self.db.all(f"SELECT * FROM documents {where} ORDER BY created_at DESC, id", params)]

    def usage(self, workspace: str) -> dict:
        row = self.db.one("SELECT COUNT(*) AS documents, COALESCE(SUM(size_bytes), 0) AS bytes, COALESCE(SUM(num_pages), 0) AS pages"
                          " FROM documents WHERE workspace=?", (workspace,))
        return {k: int(v) for k, v in row.items()}

    def passage_bytes(self) -> int:
        """About how much room all passages take, with their vectors, word counts and indexes."""
        return PASSAGE_BYTES * int(self.db.value("SELECT COALESCE(SUM(num_chunks), 0) AS n FROM documents"))

    def delete_document(self, doc_id: str) -> dict | None:
        doc = self.get_document(doc_id)
        if doc:
            with self.db.tx() as t:
                t.run("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
                t.run("DELETE FROM documents WHERE id=?", (doc_id,))
        return doc

    def move_documents(self, source: str, target: str) -> int:
        """Hand a workspace's documents to another one, skipping files that it already has."""
        with self.db.tx() as t:
            t.run("UPDATE collections SET workspace=? WHERE workspace=?", (target, source))
            return t.run("UPDATE documents SET workspace=? WHERE workspace=? AND sha256 NOT IN (SELECT sha256 FROM documents WHERE workspace=?)",
                         (target, source, target))

    # ------------------------------------------------------------------ samples a workspace has removed
    def hide_document(self, workspace: str, doc_id: str) -> None:
        self.db.run("INSERT INTO hidden(workspace, doc_id, created_at) VALUES(?,?,?) ON CONFLICT DO NOTHING", (workspace, doc_id, time.time()))

    def hidden(self, workspace: str) -> set[str]:
        return {r["doc_id"] for r in self.db.all("SELECT doc_id FROM hidden WHERE workspace=?", (workspace,))}

    def unhide_documents(self, workspace: str) -> int:
        return self.db.run("DELETE FROM hidden WHERE workspace=?", (workspace,))

    # ------------------------------------------------------------------ the processing queue
    def claim_next(self) -> dict | None:
        """Take the next document to process. Any number of servers can call this at the same time.

        Workspaces take turns, so that one person's large batch or long scan doesn't hold up everybody
        else: a workspace has one document read at a time, and whoever had the fewest processed in the
        last ten minutes goes first. A document whose server stopped halfway is picked up again once
        its lease runs out."""
        now = time.time()
        waiting = "(status='queued' OR (status='processing' AND lease_until < ?))"
        busy = "EXISTS (SELECT 1 FROM documents b WHERE b.workspace = d.workspace AND b.status='processing' AND b.lease_until >= ?)"
        for _ in range(5):  # another server may take the same document first
            with self.db.tx() as t:
                row = t.one(
                    f"SELECT id, attempts FROM documents d WHERE {waiting} AND NOT {busy} ORDER BY"
                    " (SELECT COUNT(*) FROM documents r WHERE r.workspace = d.workspace AND r.status IN ('ready', 'failed') AND r.updated_at > ?),"
                    " created_at, id LIMIT 1", (now, now, now - 600))
                if row is None:
                    return None
                if row["attempts"] >= MAX_ATTEMPTS:
                    self._update(t, row["id"], {"status": "failed", "error": "This file could not be processed. It may be damaged or too complex."})
                    continue
                if t.run(f"UPDATE documents SET status='processing', stage='read', progress=0, detail='', error=NULL, attempts=attempts+1, lease_until=?"
                         f" WHERE id=? AND {waiting}", (now + LEASE, row["id"], now)):
                    return self._document(t.one("SELECT * FROM documents WHERE id=?", (row["id"],)))
        return None

    def requeue(self, doc_id: str) -> None:
        self.update_document(doc_id, status="queued", stage="queued", progress=0.0, detail="", attempts=0, lease_until=0.0)

    # ------------------------------------------------------------------ passages
    def finish_document(self, doc_id: str, rows: list[dict], embeddings: np.ndarray, embedder: str, **fields) -> bool:
        """Save a processed document's passages and mark it ready, in one step. False if it was deleted meanwhile."""
        with self.db.tx() as t:
            if not self._update(t, doc_id, {**fields, "status": "ready", "num_chunks": len(rows), "embedder": embedder, "indexed_at": time.time()}):
                return False
            t.run("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            t.many("INSERT INTO chunks(id, doc_id, idx, type, text, page, section, metadata, figure_path, words, length, embedding)"
                   " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", [self._chunk_values(doc_id, i, r, embeddings[i]) for i, r in enumerate(rows)])
        return True

    def _chunk_values(self, doc_id: str, idx: int, r: dict, embedding: np.ndarray) -> tuple:
        text, section = _clean(r["text"]), _clean(r.get("section"))
        words = tokenize(f"{text} {section or ''}")
        postgres = self.db.kind == "postgres"  # searches inside the database, so it needs the words and a vector
        return (r["id"], doc_id, idx, r["type"], text, r.get("page"), section, json.dumps(r.get("metadata") or {}).replace("\\u0000", ""), r.get("figure_path"),
                json.dumps(Counter(words)) if postgres else None, len(words), vector_text(embedding) if postgres else embedding.astype(np.float32).tobytes())

    @staticmethod
    def _chunk(row: dict) -> ChunkRecord:
        return ChunkRecord(
            id=row["id"], doc_id=row["doc_id"], idx=row["idx"], type=row["type"], text=row["text"],
            page=row["page"], section=row["section"], metadata=json.loads(row["metadata"] or "{}"), figure_path=row["figure_path"])

    def get_chunks(self, doc_id: str) -> list[ChunkRecord]:
        return [self._chunk(r) for r in self.db.all(f"SELECT {CHUNK_COLUMNS} FROM chunks WHERE doc_id=? ORDER BY idx", (doc_id,))]

    def get_chunk(self, chunk_id: str) -> ChunkRecord | None:
        row = self.db.one(f"SELECT {CHUNK_COLUMNS} FROM chunks WHERE id=?", (chunk_id,))
        return self._chunk(row) if row else None

    def passages_with_vectors(self, doc_id: str) -> tuple[list[ChunkRecord], np.ndarray]:
        """Everything the in-memory index needs to know about a document (SQLite only)."""
        rows = self.db.all("SELECT * FROM chunks WHERE doc_id=? ORDER BY idx", (doc_id,))
        return [self._chunk(r) for r in rows], np.frombuffer(b"".join(r["embedding"] for r in rows), dtype=np.float32).reshape(len(rows), -1)

    def requeue_outdated(self, embedder: str) -> int:
        """Vectors made by another embedding model can't be compared, so those documents are read again."""
        return self.db.run("UPDATE documents SET status='queued', attempts=0 WHERE status='ready' AND embedder != ?", (embedder,))

    # ------------------------------------------------------------------ collections
    def collections(self, workspace: str) -> list[dict]:
        return self.db.all("SELECT id, name, created_at FROM collections WHERE workspace=? ORDER BY created_at, id", (workspace,))

    def add_collection(self, workspace: str, name: str) -> dict:
        row = {"id": new_id(), "name": _clean(name), "created_at": time.time()}
        self.db.run("INSERT INTO collections(id, workspace, name, created_at) VALUES(?,?,?,?)", (row["id"], workspace, row["name"], row["created_at"]))
        return row

    def rename_collection(self, workspace: str, collection_id: str, name: str) -> bool:
        return bool(self.db.run("UPDATE collections SET name=? WHERE id=? AND workspace=?", (_clean(name), collection_id, workspace)))

    def delete_collection(self, workspace: str, collection_id: str) -> bool:
        """The documents stay in the library."""
        with self.db.tx() as t:
            t.run("UPDATE documents SET collection_id=NULL WHERE collection_id=? AND workspace=?", (collection_id, workspace))
            return bool(t.run("DELETE FROM collections WHERE id=? AND workspace=?", (collection_id, workspace)))

    def close(self) -> None:
        self.db.close()
