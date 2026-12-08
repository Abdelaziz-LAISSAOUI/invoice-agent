"""Application settings, read from environment variables and `.env`."""

from decimal import Decimal
from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "dev"
    log_level: str = "INFO"

    # SecretStr keeps the key out of repr() and logs.
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"
    # Fixed before indexing (decisions M3-3): changing it means re-embedding everything
    # and a migration, since the column is vector(768).
    gemini_embedding_dim: int = 768
    # Cache of query vectors (development). Empty = no cache. Document vectors for the
    # index have their own cache, used only by `python -m app.rag.build`.
    embedding_cache_path: str = ".cache/query_embeddings.jsonl"
    # Committed query vectors (evaluation questions, demo samples), read only.
    embedding_readonly_cache_path: str = "data/rag/query_embeddings.jsonl"
    # Légifrance through PISTE (OAuth client credentials), only to download law articles
    # (python -m app.rag.legifrance). The app itself never calls it.
    piste_client_id: SecretStr | None = Field(default=None, validation_alias="OAUTH_CRED_CLIENT_ID")
    piste_client_secret: SecretStr | None = Field(
        default=None, validation_alias="OAUTH_CRED_SECRET_KEY"
    )
    piste_env: str = "sandbox"  # "sandbox" or "production" (open question 19)
    # "minimal" by default (CLAUDE.md section 3). Raise only if the evaluation shows a gain.
    gemini_thinking_level: str = "minimal"
    llm_timeout_seconds: float = 60
    # SDK retries on 408/429/5xx. Short in the web app (a visitor is waiting); the
    # evaluation runner uses longer backoff.
    llm_retry_attempts: int = 3
    llm_retry_max_delay_seconds: float = 10
    # Disk cache of model responses, for development and evaluation. Empty = no cache.
    llm_cache_dir: str = ".cache/llm"
    # Committed model answers for the demo samples, read but never written: clicking a
    # sample costs no API quota. Anything else (uploads, a changed prompt) calls the API.
    llm_demo_cache_dir: str = "data/demo_cache"
    # Replay only: never call the API; a cache miss is an error. Used by CI and tests.
    llm_replay_only: bool = False

    # Tracing to Langfuse Cloud (decisions M4-4): on only when the three values are set.
    # Tests set TRACING_ENABLED=false so they never send anything.
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str | None = None  # EU region: https://cloud.langfuse.com
    tracing_enabled: bool = True
    tracing_environment: str = "development"

    # Routing (CLAUDE.md section 10).
    review_gross_threshold: Decimal = Decimal("5000")
    client_id: str = "atelier-boreal"

    # Uploads (CLAUDE.md section 12).
    max_upload_bytes: int = 10 * 1024 * 1024

    # Demo protection. When set, every /invoices route needs the header X-Access-Token.
    access_token: SecretStr | None = None
    # Abuse and cost limits: uploads per client per minute, and uploads per day in total
    # (the free Gemini tier allows 500 requests a day; one upload uses 1 to 4).
    uploads_per_minute_per_client: int = 5
    uploads_per_day: int = 60
    # Tax questions: one generation and one embedding call each (decisions M5-3).
    questions_per_minute_per_client: int = 5
    questions_per_day: int = 100

    database_url: str = "postgresql+psycopg://invoice:invoice@localhost:5432/invoice"

    @field_validator("database_url")
    @classmethod
    def _driver(cls, value: str) -> str:
        return normalise_database_url(value)


def normalise_database_url(url: str) -> str:
    """Hosting platforms give "postgres://" or "postgresql://"; SQLAlchemy needs the driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
