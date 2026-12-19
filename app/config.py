from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    qdrant_url: AnyHttpUrl = AnyHttpUrl("http://localhost:6333")
    qdrant_api_key: SecretStr | None = None
    qdrant_collection_name: str = Field(default="prod_rag_chunks", min_length=1, max_length=128)
    qdrant_timeout_seconds: int = Field(default=10, gt=0, le=120)
    openai_api_key: SecretStr | None = None
    workspace_search_mode: Literal["hybrid", "dense"] = "hybrid"
    workspace_lexical_ranker: Literal["bm25", "tfidf", "keyword"] = "bm25"
    workspace_query_rewrite_enabled: bool = False
    workspace_answer_passage_limit: int = Field(default=6, ge=1, le=20)
    workspace_rerank_enabled: bool = False
    workspace_rerank_cache_dir: Path = Path(".local/rerank-model")
    workspace_rerank_model_dir: Path | None = None
    workspace_rerank_timeout_seconds: float = Field(default=3, gt=0, le=30)

    # Keep credentials masked when Settings is logged or inspected.
    database_url: SecretStr | None = None
    celery_broker_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    database_pool_size: int = Field(default=5, ge=1, le=100)
    database_max_overflow: int = Field(default=10, ge=0, le=100)
    database_pool_timeout_seconds: float = Field(default=30, gt=0, le=300)
    database_pool_recycle_seconds: int = Field(default=1800, gt=0, le=86400)
    database_pool_pre_ping: bool = True
    s3_bucket: str | None = None
    s3_endpoint_url: AnyHttpUrl | None = None
    s3_region: str = "us-east-1"
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    background_processing_enabled: bool = False
    monitor_stuck_upload_seconds: int = Field(default=900, ge=1, le=86400)
    monitor_slow_search_seconds: float = Field(default=10, gt=0, le=300)
    monitor_worker_heartbeat_seconds: int = Field(default=15, ge=1, le=60)
    ocr_enabled: bool = False
    ocr_language: str = Field(default="eng", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*$")
    ocr_tessdata_dir: Path | None = None
    local_api_key: SecretStr | None = None
    auth_mode: Literal["local", "auth0"] = "local"
    app_environment: Literal["development", "production"] = "development"
    auth0_domain: str | None = Field(default=None, max_length=253,
        pattern=r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
    auth0_audience: str | None = None
    auth0_client_id: str | None = None
    auth0_required_scope: str | None = None
    local_principal_id: UUID = UUID("00000000-0000-0000-0000-000000000001")
    local_upload_directory: Path = Path("data/uploads")
    local_max_upload_bytes: int = Field(default=10 * 1024 * 1024, gt=0, le=10 * 1024 * 1024)
    local_max_pdf_pages: int = Field(default=1000, gt=0, le=1000)

    @model_validator(mode="after")
    def validate_auth_configuration(self):
        if self.app_environment == "production" and self.auth_mode == "local":
            raise ValueError("Local authentication is not allowed in production.")
        if self.auth_mode == "auth0":
            values = (self.auth0_domain, self.auth0_audience, self.auth0_client_id, self.auth0_required_scope)
            if any(not value or value != value.strip() for value in values):
                raise ValueError("Auth0 domain, audience, client ID and scope are required.")
            if self.auth0_audience == self.auth0_client_id or self.local_api_key is not None:
                raise ValueError("Auth0 requires a distinct API audience and no local API key.")
            if any(char.isspace() for char in self.auth0_required_scope):
                raise ValueError("Auth0 scope must be a single permission.")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get the settings for the application."""
    return Settings()
