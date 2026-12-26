"""Database models for organization AI config, usage ledger, and embedding reindex jobs."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.types import ReindexStatus


def _utc_now() -> datetime:
    return datetime.now(UTC)


class OrganizationAIConfig(Base):
    """Organization-scoped AI provider/model preferences (never stores platform API keys)."""

    __tablename__ = "organization_ai_configs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    preferred_chat_provider: Mapped[str] = mapped_column(
        String(64), nullable=False, default="ollama"
    )
    preferred_chat_model: Mapped[str] = mapped_column(
        String(120), nullable=False, default="llama3.2"
    )
    preferred_embedding_provider: Mapped[str] = mapped_column(
        String(64), nullable=False, default="ollama"
    )
    preferred_embedding_model: Mapped[str] = mapped_column(
        String(120), nullable=False, default="nomic-embed-text"
    )
    preferred_embedding_dimensions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=768
    )
    allowed_providers_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=lambda: ["ollama"]
    )
    allowed_models_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    prefer_local: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    fallback_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    daily_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )


class AIUsageEvent(Base):
    """Structured AI invocation usage ledger (nullable fields stay honest when unknown)."""

    __tablename__ = "ai_usage_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    capability: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    locality: Mapped[str] = mapped_column(String(16), nullable=False)
    request_id: Mapped[str] = mapped_column(String(120), nullable=False, default="-")
    routing_decision_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding_input_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fallback_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    error_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, index=True
    )

    __table_args__ = (
        Index("ix_ai_usage_org_created", "organization_id", "created_at"),
        Index("ix_ai_usage_org_provider_model", "organization_id", "provider_id", "model_id"),
    )


class EmbeddingReindexJob(Base):
    """Tracks controlled embedding model migration without deleting existing valid vectors."""

    __tablename__ = "embedding_reindex_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_provider: Mapped[str] = mapped_column(String(64), nullable=False)
    target_model: Mapped[str] = mapped_column(String(120), nullable=False)
    target_dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ReindexStatus.PENDING.value, index=True
    )
    total_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    processed_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')",
            name="ck_reindex_jobs_status",
        ),
        Index("ix_reindex_org_status", "organization_id", "status"),
    )
