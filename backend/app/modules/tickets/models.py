"""Database models for support tickets, messages, assignments, and escalations."""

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
from app.core.types import TicketMessageType, TicketPriority, TicketSource, TicketStatus


def _utc_now() -> datetime:
    return datetime.now(UTC)


class TicketCounter(Base):
    """Atomic per-organization sequential ticket-number counter."""

    __tablename__ = "ticket_counters"

    organization_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    next_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    __table_args__ = (CheckConstraint("next_number >= 1", name="ck_ticket_counters_positive"),)


class Ticket(Base):
    """Tenant-isolated support ticket with optimistic concurrency & idempotent handoff lock."""

    __tablename__ = "tickets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ticket_number: Mapped[str] = mapped_column(String(32), nullable=False)
    customer_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Non-null ONLY while ticket is active (open..waiting_for_internal_review).
    # Enforces at most one active handoff ticket per (org, conversation) on SQLite & PostgreSQL.
    active_conversation_lock: Mapped[str | None] = mapped_column(String(36), nullable=True)
    agent_execution_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("agent_executions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=TicketStatus.OPEN.value, index=True
    )
    priority: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TicketPriority.NORMAL.value, index=True
    )
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="general", index=True)
    source: Mapped[str] = mapped_column(
        String(24), nullable=False, default=TicketSource.CUSTOMER.value, index=True
    )
    handoff_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    handoff_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_refs_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    assigned_to_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    last_modified_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    reopen_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_assigned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reopened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'assigned', 'in_progress', 'waiting_for_customer', "
            "'waiting_for_internal_review', 'resolved', 'closed')",
            name="ck_tickets_status",
        ),
        CheckConstraint(
            "priority IN ('low', 'normal', 'high', 'urgent')",
            name="ck_tickets_priority",
        ),
        CheckConstraint(
            "source IN ('customer', 'ai_handoff', 'operator', 'api')",
            name="ck_tickets_source",
        ),
        CheckConstraint("version >= 1", name="ck_tickets_version_positive"),
        UniqueConstraint("organization_id", "ticket_number", name="uq_tickets_org_number"),
        UniqueConstraint(
            "organization_id",
            "active_conversation_lock",
            name="uq_tickets_org_active_conversation",
        ),
        UniqueConstraint(
            "organization_id",
            "agent_execution_id",
            name="uq_tickets_org_agent_execution",
        ),
        Index("ix_tickets_org_status_priority", "organization_id", "status", "priority"),
        Index("ix_tickets_org_assignee", "organization_id", "assigned_to_user_id"),
        Index("ix_tickets_org_customer", "organization_id", "customer_user_id"),
    )


class TicketMessage(Base):
    """Ticket message separating customer-visible replies from private internal operator notes."""

    __tablename__ = "ticket_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ticket_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    message_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=TicketMessageType.CUSTOMER_REPLY.value
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    is_internal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    conversation_message_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("conversation_messages.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, index=True
    )

    __table_args__ = (
        CheckConstraint(
            "message_type IN ('customer_reply', 'operator_reply', 'internal_note', 'system_event')",
            name="ck_ticket_messages_type",
        ),
        CheckConstraint(
            "message_type != 'internal_note' OR is_internal = TRUE",
            name="ck_ticket_messages_internal_flag",
        ),
        Index(
            "ix_ticket_messages_org_ticket_created",
            "organization_id",
            "ticket_id",
            "created_at",
        ),
    )


class TicketAssignmentHistory(Base):
    """Immutable audit history of ticket assignment, reassignment, and unassignment events."""

    __tablename__ = "ticket_assignment_history"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ticket_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    previous_assignee_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    new_assignee_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    assigned_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, index=True
    )

    __table_args__ = (
        Index("ix_ticket_assign_hist_org_ticket", "organization_id", "ticket_id", "created_at"),
    )


class TicketEscalation(Base):
    """Immutable history of ticket escalations with optional idempotency key."""

    __tablename__ = "ticket_escalations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ticket_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    escalated_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    previous_priority: Mapped[str] = mapped_column(String(16), nullable=False)
    new_priority: Mapped[str] = mapped_column(String(16), nullable=False)
    previous_assignee_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    new_assignee_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, index=True
    )

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "ticket_id",
            "idempotency_key",
            name="uq_ticket_escalations_idempotency",
        ),
        Index("ix_ticket_escalations_org_ticket", "organization_id", "ticket_id", "created_at"),
    )
