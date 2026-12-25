"""Application settings, loaded from environment variables or a .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT_DIR = PACKAGE_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="DOCUMIND_", extra="ignore")

    data_dir: Path = Path("data")

    # Sample library: files here are indexed once and shown to every visitor, read-only.
    seed_samples: bool = True
    samples_dir: Path = ROOT_DIR / "samples"
    # A data directory prepared at build time. It is copied to `data_dir` on first start so a
    # fresh container is ready to answer immediately.
    seed_dir: Path | None = None

    # Public hosting: every browser gets its own private workspace, uploads expire, and the
    # limits below apply. Leave off for a personal install.
    public_mode: bool = False
    upload_ttl_hours: float = 24.0
    max_docs_per_visitor: int = 12
    uploads_per_hour: int = 30
    questions_per_minute: int = 30

    # Sentence embeddings: a quantised all-MiniLM-L6-v2 that ships with the package.
    embedding_model_dir: Path = PACKAGE_DIR / "models" / "minilm"
    threads: int = 0  # CPU threads for the models; 0 lets the runtime decide

    # Chunking (sizes are in words, roughly 1.3 tokens each)
    chunk_size: int = 160
    chunk_overlap: int = 30

    # Retrieval
    top_k: int = 6
    candidate_pool: int = 30
    mmr_lambda: float = 0.8
    min_relevance: float = 0.0

    # OCR and vision
    enable_ocr: bool = True
    ocr_backend: str = "auto"  # auto | tesseract | rapidocr
    min_text_chars_for_digital_page: int = 40
    min_image_size: int = 120
    enable_vision_captions: bool = True
    max_figures_captioned_per_doc: int = 12

    # Optional generated answers. Without a key, answers are assembled from exact passages.
    llm_model: str = "claude-opus-5-5"
    llm_effort: str = "medium"
    llm_max_tokens: int = 8000
    llm_enabled: bool = True

    max_upload_mb: int = 50
    max_pages: int = 400

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def figures_dir(self) -> Path:
        return self.data_dir / "figures"

    @property
    def layouts_dir(self) -> Path:
        return self.data_dir / "layouts"

    @property
    def pages_dir(self) -> Path:
        return self.data_dir / "pages"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "documind.sqlite3"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.uploads_dir, self.figures_dir, self.layouts_dir, self.pages_dir):
            d.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
