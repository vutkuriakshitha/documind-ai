from pathlib import Path

import pytest

from documind.config import Settings
from documind.pipeline import DocuMind

ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = ROOT / "samples"


@pytest.fixture(autouse=True)
def no_api_key(monkeypatch):
    """Answers must work without a language model, so tests never call one."""
    monkeypatch.setattr("documind.generation.get_client", lambda: None)
    monkeypatch.setattr("documind.pipeline.get_client", lambda: None, raising=False)


def make_settings(data_dir: Path, **overrides) -> Settings:
    return Settings(**{"data_dir": data_dir, "seed_samples": False, "seed_dir": None, "llm_enabled": False, "_env_file": None, **overrides})


@pytest.fixture(scope="session")
def samples_dir() -> Path:
    return SAMPLES_DIR


@pytest.fixture(scope="session")
def indexed(tmp_path_factory) -> DocuMind:
    """A library with all sample documents indexed."""
    dm = DocuMind(make_settings(tmp_path_factory.mktemp("data")))
    for path in sorted(SAMPLES_DIR.iterdir()):
        doc = dm.ingest_path(path)
        assert doc["status"] == "ready", doc
    return dm
