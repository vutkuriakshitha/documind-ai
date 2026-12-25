"""One small interface over SQLite and PostgreSQL.

SQLite needs no setup and suits a personal install. PostgreSQL lets several web servers share one
database, and keeps accounts and documents when a server restarts. The SQL in this project is
written once, with `?` placeholders, and sticks to what both databases understand.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger(__name__)
VECTOR_SIZE = 384


def _with_types(schema: str, **types: str) -> str:
    for name, type_name in types.items():
        schema = schema.replace("{" + name + "}", type_name)
    return schema


class Session:
    """Runs statements on one connection. Rows come back as dictionaries."""

    def __init__(self, execute, executemany):
        self._execute, self._executemany = execute, executemany

    def run(self, sql: str, params: tuple = ()) -> int:
        """Run a statement and return the number of rows it changed."""
        return self._execute(sql, params).rowcount

    def many(self, sql: str, rows: list[tuple]) -> None:
        if rows:
            self._executemany(sql, rows)

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self._execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple = ()) -> dict | None:
        row = self._execute(sql, params).fetchone()
        return dict(row) if row else None

    def value(self, sql: str, params: tuple = ()):
        row = self.one(sql, params)
        return next(iter(row.values())) if row else None


class Database:
    """Shared behaviour: single statements are their own transaction, `tx()` groups several."""

    kind = ""

    @contextmanager
    def tx(self) -> Iterator[Session]:
        raise NotImplementedError
        yield

    def run(self, sql: str, params: tuple = ()) -> int:
        with self.tx() as t:
            return t.run(sql, params)

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.tx() as t:
            return t.all(sql, params)

    def one(self, sql: str, params: tuple = ()) -> dict | None:
        with self.tx() as t:
            return t.one(sql, params)

    def value(self, sql: str, params: tuple = ()):
        with self.tx() as t:
            return t.value(sql, params)

    def create(self, schema: str) -> None:
        """Create tables that don't exist yet. Names in braces stand for the types that differ."""
        raise NotImplementedError

    def columns(self, table: str) -> set[str]:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class SQLite(Database):
    kind = "sqlite"

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        self._session = Session(self._conn.execute, self._conn.executemany)
        self._depth = 0

    @contextmanager
    def tx(self) -> Iterator[Session]:
        with self._lock:
            self._depth += 1
            try:
                yield self._session
                if self._depth == 1:
                    self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                self._depth -= 1

    def create(self, schema: str) -> None:
        with self._lock:
            self._conn.executescript(_with_types(schema, blob="BLOB", real="REAL", vector="BLOB", words="TEXT"))

    def columns(self, table: str) -> set[str]:
        return {r["name"] for r in self.all(f"PRAGMA table_info({table})")}

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class Postgres(Database):
    kind = "postgres"
    SCHEMA_LOCK = 7_301_944  # any fixed number: servers that start together take turns creating tables

    def __init__(self, url: str, pool_size: int = 5):
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        # Hosted databases sleep when idle and drop their connections, so each connection is
        # checked before use and idle ones are closed. Statements aren't prepared on the server,
        # because connection poolers such as PgBouncer don't support that.
        self._pool = ConnectionPool(
            url, min_size=0, max_size=pool_size, max_idle=120, timeout=20, open=True, check=ConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "prepare_threshold": None, "connect_timeout": 15},
        )

    @contextmanager
    def tx(self) -> Iterator[Session]:
        with self._pool.connection() as conn:
            cursor = conn.cursor()

            def execute(sql, params=()):
                return cursor.execute(sql.replace("?", "%s"), params or None)

            def executemany(sql, rows):
                return cursor.executemany(sql.replace("?", "%s"), rows)

            yield Session(execute, executemany)

    def create(self, schema: str) -> None:
        with self._pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (self.SCHEMA_LOCK,))
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            conn.execute(_with_types(schema, blob="BYTEA", real="DOUBLE PRECISION", vector=f"vector({VECTOR_SIZE})", words="TEXT[]"))

    def columns(self, table: str) -> set[str]:
        rows = self.all("SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = ?", (table,))
        return {r["column_name"] for r in rows}

    def close(self) -> None:
        self._pool.close()


def connect(target: str | Path, pool_size: int = 5) -> Database:
    """A PostgreSQL URL, or the path of a SQLite file."""
    if str(target).startswith(("postgres://", "postgresql://")):
        return Postgres(str(target), pool_size)
    return SQLite(Path(target))
