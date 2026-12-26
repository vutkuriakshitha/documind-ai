"""Uploaded files and what is derived from them.

With PostgreSQL the database holds every file and the local folder is only a cache, so any server
can open any document and a restart loses nothing. With SQLite the folder is the storage.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path

from .db import Database

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    key TEXT PRIMARY KEY,
    data {blob} NOT NULL,
    size BIGINT NOT NULL,
    created_at {real} NOT NULL
);
"""


class Files:
    def __init__(self, root: Path, shared: Database | None = None, cache_mb: int = 300):
        self.root, self.shared, self.cache_mb = Path(root), shared, cache_mb
        self.root.mkdir(parents=True, exist_ok=True)
        self._trimming = threading.Lock()
        if shared:
            shared.create(SCHEMA)

    def _local(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise FileNotFoundError(key)
        return path

    def _write(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f".{path.name}.{os.getpid()}-{threading.get_ident()}")
        part.write_bytes(data)
        part.replace(path)  # readers see the old file or the whole new one, never half of it

    def save(self, key: str, data: bytes) -> None:
        self._write(self._local(key), data)
        if self.shared:
            self.shared.run("INSERT INTO files(key, data, size, created_at) VALUES(?,?,?,?)"
                            " ON CONFLICT(key) DO UPDATE SET data=excluded.data, size=excluded.size", (key, data, len(data), time.time()))

    def cache(self, key: str, data: bytes) -> Path:
        """Keep something that can be made again, such as a page image, on this server only."""
        path = self._local(key)
        self._write(path, data)
        return path

    def cached(self, key: str) -> Path | None:
        path = self._local(key)
        return path if path.exists() else None

    def path(self, key: str) -> Path:
        """Where the file is on this server, fetching it from the database if needed."""
        path = self._local(key)
        try:
            if time.time() - path.stat().st_mtime > 3600:
                os.utime(path)  # marks it as recently used
            return path
        except FileNotFoundError:
            pass
        row = self.shared.one("SELECT data FROM files WHERE key=?", (key,)) if self.shared else None
        if row is None:
            raise FileNotFoundError(key)
        self._write(path, bytes(row["data"]))
        return path

    def delete(self, *keys: str) -> None:
        """Delete files. A key that ends in "/" deletes everything in that folder."""
        for key in keys:
            path = self._local(key)
            if key.endswith("/"):
                shutil.rmtree(path, ignore_errors=True)
                if self.shared:
                    self.shared.run("DELETE FROM files WHERE key LIKE ?", (key + "%",))
            else:
                path.unlink(missing_ok=True)
                if self.shared:
                    self.shared.run("DELETE FROM files WHERE key=?", (key,))

    def total_bytes(self) -> int:
        """Size of everything that is stored for good: uploads, figures and layouts."""
        if self.shared:
            return int(self.shared.value("SELECT COALESCE(SUM(size), 0) AS n FROM files"))
        return sum(p.stat().st_size for folder in ("uploads", "figures", "layouts") for p in (self.root / folder).rglob("*") if p.is_file())

    def trim(self) -> int:
        """Drop the least recently used files when the local cache is over its limit."""
        if not self.shared or not self._trimming.acquire(blocking=False):
            return 0
        try:
            found = []
            for path in self.root.rglob("*"):
                try:
                    if path.is_file() and "samples" not in path.relative_to(self.root).parts[:1]:
                        s = path.stat()
                        found.append((s.st_mtime, s.st_size, path))
                except FileNotFoundError:
                    continue
            excess, removed = sum(size for _, size, _ in found) - self.cache_mb * 1048576, 0
            for modified, size, path in sorted(found):
                if excess <= 0 or time.time() - modified < 600:  # may be in use
                    break
                path.unlink(missing_ok=True)
                excess, removed = excess - size, removed + 1
            return removed
        finally:
            self._trimming.release()
