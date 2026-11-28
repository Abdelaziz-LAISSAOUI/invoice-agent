"""Application settings, read from environment variables and `.env`."""

from decimal import Decimal
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "dev"
    log_level: str = "INFO"

    # SecretStr keeps the key out of repr() and logs.
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"
    # "minimal" by default (CLAUDE.md section 3). Raise only if the evaluation shows a gain.
    gemini_thinking_level: str = "minimal"
    llm_timeout_seconds: float = 60
    # Disk cache of model responses, for development and evaluation. Empty = no cache.
    llm_cache_dir: str = ".cache/llm"
    # Replay only: never call the API; a cache miss is an error. Used by CI and tests.
    llm_replay_only: bool = False

    # Routing (CLAUDE.md section 10).
    review_gross_threshold: Decimal = Decimal("5000")
    client_id: str = "atelier-boreal"

    # Uploads (CLAUDE.md section 12).
    max_upload_bytes: int = 10 * 1024 * 1024

    database_url: str = "postgresql+psycopg://invoice:invoice@localhost:5432/invoice"


@lru_cache
def get_settings() -> Settings:
    return Settings()
