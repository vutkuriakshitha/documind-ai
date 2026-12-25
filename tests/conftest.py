"""The suite runs on SQLite. Set DOCUMIND_TEST_DATABASE_URL to run all of it on PostgreSQL."""

import os
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from documind.api import create_app
from documind.config import Settings
from documind.pipeline import DocuMind

ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = ROOT / "samples"
POSTGRES = os.environ.get("DOCUMIND_TEST_DATABASE_URL", "")
_schemas: list[str] = []


@pytest.fixture(autouse=True)
def no_api_key(monkeypatch):
    """Answers must work without a language model, so tests never call one."""
    monkeypatch.setattr("documind.pipeline.get_client", lambda: None)


def fresh_database() -> str:
    """An empty PostgreSQL schema, or nothing to use a SQLite file."""
    if not POSTGRES:
        return ""
    import psycopg

    schema = f"test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(POSTGRES, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute(f"CREATE SCHEMA {schema}")
    _schemas.append(schema)
    return f"{POSTGRES}{'&' if '?' in POSTGRES else '?'}options={quote(f'-csearch_path={schema},public')}"


def pytest_sessionfinish():
    if _schemas:
        import psycopg

        with psycopg.connect(POSTGRES, autocommit=True) as conn:
            for schema in _schemas:
                conn.execute(f"DROP SCHEMA {schema} CASCADE")


def make_settings(data_dir: Path, **overrides) -> Settings:
    defaults = {"data_dir": data_dir, "database_url": fresh_database(), "seed_samples": False, "seed_dir": None, "llm_enabled": False, "_env_file": None}
    return Settings(**{**defaults, **overrides})


@pytest.fixture(scope="session")
def samples_dir() -> Path:
    return SAMPLES_DIR


@pytest.fixture(scope="session")
def indexed(tmp_path_factory):
    """A library with all sample documents indexed."""
    dm = DocuMind(make_settings(tmp_path_factory.mktemp("data")))
    for path in sorted(SAMPLES_DIR.iterdir()):
        doc = dm.ingest_path(path)
        assert doc["status"] == "ready", doc
    yield dm
    dm.close()


def wait_ready(client, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        docs = client.get("/api/documents").json()
        if docs and all(d["status"] in ("ready", "failed") for d in docs):
            return docs
        time.sleep(0.1)
    raise AssertionError("documents did not finish processing")


@pytest.fixture(scope="module")
def public_app(tmp_path_factory):
    """The hosted setup: samples for everyone, accounts, private workspaces, limits."""
    settings = make_settings(tmp_path_factory.mktemp("public"), seed_samples=True, public_mode=True, max_docs_per_visitor=2, max_docs_per_account=4,
                             max_upload_mb=1, uploads_per_hour=8, questions_per_minute=6)
    service = DocuMind(settings)
    for doc_id in service.missing_samples():
        service.process(doc_id)
    app = create_app(service)
    with TestClient(app):
        yield app, service


def visitor(app, address: str) -> TestClient:
    """A browser of its own, with its own cookies and address."""
    return TestClient(app, headers={"x-forwarded-for": address})
