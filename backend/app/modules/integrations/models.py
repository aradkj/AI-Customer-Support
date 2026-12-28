"""Database models for organization-scoped integrations, webhook deliveries & replay protection."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def _utc_now() -> datetime:
    return datetime.now(UTC)


class IntegrationInstance(Base):
    """Organization-scoped integration configuration (never exposes raw secrets on read)."""

    __tablename__ = "integration_instances"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider_type: Mapped[str] = mapped_column(String(48), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    endpoint_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    secret_hint: Mapped[str | None] = mapped_column(String(16), nullable=True)
    signing_secret_digest: Mapped[str | None] = mapped_column(String(128), nullable=True)
    signing_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    subscribed_events_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    last_health_state: Mapped[str] = mapped_column(String(24), nullable=False, default="unknown")
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    __table_args__ = (
        CheckConstraint(
            "provider_type IN ('webhook', 'reference_echo')",
            name="ck_integrations_provider_type",
        ),
        CheckConstraint(
            "status IN ('active', 'disabled', 'error')",
            name="ck_integrations_status",
        ),
        CheckConstraint(
            "last_health_state IN ('healthy', 'degraded', 'unhealthy', 'unknown')",
            name="ck_integrations_health_state",
        ),
        Index("ix_integrations_org_status", "organization_id", "status"),
    )


class WebhookDelivery(Base):
    """Durable, idempotent outbound webhook delivery/outbox record."""

    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    integration_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("integration_instances.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    payload_version: Mapped[str] = mapped_column(String(16), nullable=False, default="v1")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    terminal_failure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'delivered', 'failed', 'skipped')",
            name="ck_webhook_deliveries_status",
        ),
        UniqueConstraint(
            "organization_id",
            "integration_id",
            "idempotency_key",
            name="uq_webhook_deliveries_idempotency",
        ),
        Index(
            "ix_webhook_deliveries_org_integration",
            "organization_id",
            "integration_id",
            "created_at",
        ),
        Index(
            "ix_webhook_deliveries_due",
            "status",
            "next_retry_at",
            "lease_expires_at",
        ),
    )


class WebhookSchedulerState(Base):
    """Durable singleton round-robin cursor for fair multi-tenant webhook discovery."""

    __tablename__ = "webhook_scheduler_state"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    last_org_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )


class WebhookReplayNonce(Base):
    """Inbound webhook replay-protection ledger."""

    __tablename__ = "webhook_replay_nonces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    integration_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("integration_instances.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    nonce: Mapped[str] = mapped_column(String(128), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "integration_id",
            "nonce",
            name="uq_webhook_replay_nonce",
        ),
    )
