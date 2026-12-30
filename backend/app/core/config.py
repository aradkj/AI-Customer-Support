"""Application settings loaded from environment variables."""

import re
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

_ALLOWED_PROD_DB_DRIVERS: frozenset[str] = frozenset({"postgresql+psycopg"})


class Settings(BaseSettings):
    """Typed, validated runtime configuration.

    No secrets are hardcoded for production use; override via environment variables.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "AI Customer Support Platform"
    app_env: Literal["development", "testing", "staging", "production"] = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"

    # Security
    secret_key: str = Field(
        default="dev-only-insecure-secret-key-change-before-production",
        min_length=16,
    )
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=30, ge=5, le=1440)
    refresh_token_expire_days: int = Field(default=14, ge=1, le=90)
    invitation_expire_hours: int = Field(default=72, ge=1, le=720)
    auth_rate_limit_requests: int = Field(default=20, ge=1, le=1000)
    auth_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    allowed_origins: str = "http://localhost:5173,http://localhost:3000"

    # Database
    database_url: str = "sqlite:///./data/support_platform_dev.db"
    database_echo: bool = False
    database_pool_size: int = Field(default=10, ge=1, le=100)
    database_max_overflow: int = Field(default=20, ge=0, le=200)
    database_pool_timeout_seconds: int = Field(default=30, ge=1, le=120)
    database_pool_recycle_seconds: int = Field(default=1800, ge=60, le=86400)

    # Redis & Multi-Replica Event Bus (Phase 7.2)
    redis_url: str = "redis://localhost:6379/0"
    event_bus_backend: Literal["memory", "redis"] = "memory"
    event_bus_stream_prefix: str = "support:events"
    event_bus_stream_maxlen: int = Field(default=1000, ge=50, le=100000)

    # AI Providers (Phase 3)
    ollama_base_url: str = "http://localhost:11434"
    default_local_model: str = "llama3.2"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com"
    openai_allowed_hostnames: str = "api.openai.com"
    openai_default_model: str = "gpt-4o-mini"
    openai_embedding_model: str = "text-embedding-3-small"
    openai_embedding_dimensions: int = Field(default=1536, ge=1, le=4096)
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    allow_cloud_fallback_default: bool = False
    provider_timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    provider_max_retries: int = Field(default=2, ge=0, le=5)
    provider_health_ttl_seconds: int = Field(default=60, ge=5, le=3600)

    # Storage
    document_storage_path: str = "./data/uploads"
    max_upload_size_mb: int = Field(default=25, ge=1, le=200)
    max_docx_uncompressed_mb: int = Field(default=50, ge=1, le=500)
    max_document_chunks: int = Field(default=5000, ge=10, le=50000)

    # Embeddings & RAG (Phase 2)
    embedding_provider: Literal["ollama", "unconfigured"] = "unconfigured"
    embedding_model: str = "nomic-embed-text"
    embedding_dimensions: int = Field(default=768, ge=1, le=4096)
    chunk_max_chars: int = Field(default=1200, ge=100, le=10000)
    chunk_overlap_chars: int = Field(default=150, ge=0, le=2000)
    rag_default_top_k: int = Field(default=5, ge=1, le=50)
    rag_candidate_limit: int = Field(default=25, ge=5, le=200)
    rag_rrf_k: int = Field(default=60, ge=1, le=200)
    rag_min_score_threshold: float = Field(default=0.01, ge=0.0, le=1.0)
    processing_max_attempts: int = Field(default=3, ge=1, le=10)

    # Support Agent (Phase 4)
    agent_max_history_messages: int = Field(default=10, ge=1, le=50)
    agent_max_history_chars: int = Field(default=6000, ge=500, le=50000)
    agent_max_excerpt_chars: int = Field(default=1200, ge=200, le=4000)
    agent_max_graph_steps: int = Field(default=20, ge=5, le=50)

    # Integrations & Webhooks (Phase 6.1 / 6.2 / 6.2.1 / 7)
    webhook_max_body_bytes: int = Field(default=262144, ge=1024, le=10485760)
    webhook_max_payload_bytes: int = Field(default=131072, ge=1024, le=1048576)
    webhook_max_response_bytes: int = Field(default=65536, ge=1024, le=1048576)
    webhook_max_attempts: int = Field(default=3, ge=1, le=10)
    webhook_nonce_ttl_seconds: int = Field(default=86400, ge=300, le=604800)
    webhook_encryption_key: str = ""
    webhook_encryption_key_id: str = "k1"
    webhook_encryption_previous_keys: str = ""
    webhook_worker_database_url: str = ""
    webhook_lease_seconds: int = Field(default=60, ge=5, le=600)
    webhook_worker_poll_seconds: float = Field(default=2.0, ge=0.2, le=60.0)
    webhook_worker_batch_size: int = Field(default=20, ge=1, le=200)

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        normalized = value.upper().strip()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if normalized not in allowed:
            raise ValueError(f"log_level must be one of {sorted(allowed)}")
        return normalized

    @field_validator("api_v1_prefix")
    @classmethod
    def ensure_leading_slash(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith("/"):
            cleaned = f"/{cleaned}"
        return cleaned

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @staticmethod
    def _validate_production_key_material(key: str, *, label: str) -> None:
        """Enforce production strength rules without ever echoing key material."""
        cleaned = key.strip()
        if not cleaned or len(cleaned) < 32:
            raise ValueError(
                f"{label} must be set to a dedicated secret (>= 32 characters) in production."
            )
        lower = cleaned.lower()
        forbidden_markers = (
            "dev-only-",
            "change-me",
            "placeholder",
            "dev-only-webhook-encryption-key",
        )
        if any(marker in lower for marker in forbidden_markers):
            raise ValueError(f"{label} must not use a development/placeholder value in production.")
        if len(set(cleaned)) < 8:
            raise ValueError(f"{label} has insufficient character entropy for production.")

    def validate_webhook_encryption_config(self) -> None:
        """Validate encryption key ID, key ring uniqueness, and strength of ALL keys."""
        key_id_re = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$")
        if not key_id_re.match(self.webhook_encryption_key_id):
            raise ValueError("WEBHOOK_ENCRYPTION_KEY_ID format is invalid.")

        seen_ids: set[str] = {self.webhook_encryption_key_id}
        previous_entries: list[tuple[str, str]] = []
        for item in self.webhook_encryption_previous_keys.split(","):
            cleaned = item.strip()
            if not cleaned:
                continue
            if ":" not in cleaned:
                raise ValueError(
                    "WEBHOOK_ENCRYPTION_PREVIOUS_KEYS entries must use 'key_id:secret' format."
                )
            kid, secret = cleaned.split(":", 1)
            kid = kid.strip()
            secret = secret.strip()
            if not key_id_re.match(kid) or not secret:
                raise ValueError("Malformed entry in WEBHOOK_ENCRYPTION_PREVIOUS_KEYS.")
            if kid in seen_ids:
                raise ValueError(
                    f"Duplicate key_id '{kid}' in webhook encryption key ring configuration."
                )
            seen_ids.add(kid)
            previous_entries.append((kid, secret))

        if self.is_production:
            self._validate_production_key_material(
                self.webhook_encryption_key, label="WEBHOOK_ENCRYPTION_KEY"
            )
            for kid, secret in previous_entries:
                self._validate_production_key_material(
                    secret, label=f"WEBHOOK_ENCRYPTION_PREVIOUS_KEYS[{kid}]"
                )

    @staticmethod
    def _validate_production_database_url(database_url: str) -> None:
        """Strictly allowlist supported PostgreSQL URL schemes without leaking credentials."""
        cleaned = (database_url or "").strip()
        if not cleaned:
            raise ValueError(
                "DATABASE_URL must use a supported PostgreSQL scheme (postgresql+psycopg) "
                "in production."
            )
        try:
            parsed = make_url(cleaned)
        except Exception:
            # Suppress parser exception chain so raw credentials never leak in tracebacks.
            raise ValueError("DATABASE_URL is malformed and cannot be parsed safely.") from None
        if parsed.drivername not in _ALLOWED_PROD_DB_DRIVERS:
            raise ValueError(
                "DATABASE_URL must use an explicitly supported PostgreSQL scheme "
                f"({', '.join(sorted(_ALLOWED_PROD_DB_DRIVERS))}) in production."
            )
        if not parsed.host or not parsed.database:
            raise ValueError("DATABASE_URL must specify both host and database name in production.")

    def validate_production_safety(self) -> None:
        """Fail fast if unsafe defaults or non-production backends are used in production."""
        if self.is_production:
            self._validate_production_key_material(self.secret_key, label="SECRET_KEY")
            if self.debug:
                raise ValueError("DEBUG must be false in production.")
        self.validate_webhook_encryption_config()
        if self.is_production:
            self._validate_production_database_url(self.database_url)
            if "*" in self.cors_origins:
                raise ValueError("ALLOWED_ORIGINS must not contain wildcard '*' in production.")


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    settings = Settings()
    settings.validate_production_safety()
    return settings
