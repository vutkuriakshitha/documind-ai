"""Application settings, loaded from environment variables or a .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT_DIR = PACKAGE_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="DOCUMIND_", extra="ignore")

    data_dir: Path = Path("data")
    # A PostgreSQL address such as postgresql://user:password@host/name. Accounts, documents and chats
    # are kept there, and any number of servers can share it. Empty means a SQLite file in `data_dir`.
    database_url: str = ""
    database_pool: int = 5
    file_cache_mb: int = 300  # with PostgreSQL, local copies of recently used files

    # Sample library: files here are indexed once and shown to every visitor, read-only.
    seed_samples: bool = True
    samples_dir: Path = ROOT_DIR / "samples"
    # The sample library, indexed at build time. It is copied into `data_dir` on first start so a
    # fresh container is ready to answer immediately.
    seed_dir: Path | None = None

    # Public hosting: people can create accounts, visitors get a private workspace that expires, and
    # the limits below apply. Leave off for a personal install, which has one library and no login.
    public_mode: bool = False
    upload_ttl_hours: float = 24.0  # guests only; files in an account stay
    max_docs_per_visitor: int = 5
    max_docs_per_account: int = 60
    account_storage_mb: int = 50
    total_storage_mb: int = 0  # stop accepting uploads when all files and passages together take this much; 0 means no limit
    uploads_per_hour: int = 30
    questions_per_minute: int = 30
    client_ip_header: str = "x-forwarded-for"  # set by the proxy in front of the server

    # The site's public address. Render sets it by itself.
    site_url: str = Field(default="", validation_alias=AliasChoices("DOCUMIND_SITE_URL", "RENDER_EXTERNAL_URL", "site_url"))
    # Free hosting that sleeps without visitors: stay awake during these hours (UTC), for example 00:30-20:30.
    awake_hours: str = ""
    # Email for forgotten passwords, sent with a free Brevo account. Links in it start with the site's
    # address above. Without a key, people get a recovery code when they sign up.
    brevo_api_key: str = Field(default="", validation_alias=AliasChoices("BREVO_API_KEY", "brevo_api_key"))
    email_sender: str = ""  # an address that is confirmed in Brevo; empty means the first one there
    # Uploads start at once. This is how often an idle server also looks for work that another server
    # left behind. Each look wakes a database that sleeps when idle.
    queue_check_minutes: float = 15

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
    answer_cache: int = 500  # answers kept in memory, for questions that many people ask

    # OCR and vision
    enable_ocr: bool = True
    ocr_backend: str = "auto"  # auto | tesseract | rapidocr
    min_text_chars_for_digital_page: int = 40
    min_image_size: int = 120
    enable_vision_captions: bool = True
    max_figures_captioned_per_doc: int = 12

    # Optional written answers. Without a key, answers are assembled from exact passages. `LLM_API_KEY`
    # works with any service that offers the "chat completions" format; Groq has a free plan.
    llm_enabled: bool = True
    llm_api_key: str = Field(default="", validation_alias=AliasChoices("LLM_API_KEY", "llm_api_key"))
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_models: str = "openai/gpt-oss-120b,openai/gpt-oss-20b"  # tried in this order when one is busy
    written_answers_per_day: int = 20  # for each visitor, so that a free allowance is shared fairly
    llm_model: str = "claude-opus-5-5"  # with ANTHROPIC_API_KEY instead
    llm_effort: str = "medium"
    llm_max_tokens: int = 8000

    max_upload_mb: int = 50
    # Each person's documents are read one after another, so a long scan holds up only its owner until
    # this many people have one at the same time. Every extra one can need 100 MB of memory.
    documents_at_once: int = 2
    max_pages: int = 400  # the rest of a longer PDF is left out
    max_ocr_per_doc: int = 400  # scanned pages read with OCR, and the same number of figures; OCR is the slow part

    @property
    def database(self) -> str | Path:
        return self.database_url or self.data_dir / "documind.sqlite3"


@lru_cache
def get_settings() -> Settings:
    return Settings()
