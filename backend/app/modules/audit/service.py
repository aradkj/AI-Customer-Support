"""Centralized audit logging service with secret redaction."""

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import request_id_ctx
from app.core.types import AuditOutcome
from app.modules.audit.models import AuditEvent

logger = logging.getLogger(__name__)

_REDACTED_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "current_password",
        "new_password",
        "token",
        "access_token",
        "refresh_token",
        "invitation_token",
        "token_hash",
        "secret",
        "secret_key",
        "api_key",
        "authorization",
        "credential",
        "credentials",
    }
)


def sanitize_metadata(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Recursively strip or redact secret-bearing keys from audit metadata."""
    if not raw:
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        lowered = key.lower().strip()
        if lowered in _REDACTED_KEYS or any(
            frag in lowered for frag in ("password", "secret", "token", "api_key")
        ):
            cleaned[key] = "[REDACTED]"
        elif isinstance(value, dict):
            cleaned[key] = sanitize_metadata(value)
        elif isinstance(value, list):
            cleaned[key] = [
                sanitize_metadata(item) if isinstance(item, dict) else item for item in value
            ]
        else:
            cleaned[key] = value
    return cleaned


class AuditService:
    """Writes structured audit events transactionally or best-effort."""

    def record(
        self,
        session: Session,
        *,
        action: str,
        target_type: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        organization_id: str | None = None,
        actor_user_id: str | None = None,
        actor_email: str | None = None,
        target_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> AuditEvent:
        """Stage an audit event on the caller's session so it commits atomically."""
        event = AuditEvent(
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_email=actor_email,
            action=action,
            target_type=target_type,
            target_id=target_id,
            outcome=outcome.value,
            request_id=request_id or request_id_ctx.get(),
            metadata_json=sanitize_metadata(metadata),
        )
        session.add(event)
        return event

    def record_and_commit(
        self,
        session: Session,
        *,
        action: str,
        target_type: str,
        outcome: AuditOutcome,
        organization_id: str | None = None,
        actor_user_id: str | None = None,
        actor_email: str | None = None,
        target_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AuditEvent | None:
        """Best-effort commit for standalone security events (e.g. failed login/access denied)."""
        try:
            event = self.record(
                session,
                action=action,
                target_type=target_type,
                outcome=outcome,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                actor_email=actor_email,
                target_id=target_id,
                metadata=metadata,
            )
            session.commit()
            return event
        except Exception:  # pragma: no cover - defensive logging path
            session.rollback()
            logger.exception("Failed to persist best-effort audit event", extra={"action": action})
            return None

    def list_for_organization(
        self,
        session: Session,
        *,
        organization_id: str,
        action: str | None = None,
        outcome: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[AuditEvent], int]:
        """List audit events strictly scoped to a single organization."""
        filters = [AuditEvent.organization_id == organization_id]
        if action:
            filters.append(AuditEvent.action == action)
        if outcome:
            filters.append(AuditEvent.outcome == outcome)

        total_stmt = select(func.count(AuditEvent.id)).where(*filters)
        total = int(session.execute(total_stmt).scalar_one())

        stmt = (
            select(AuditEvent)
            .where(*filters)
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list(session.execute(stmt).scalars().all())
        return items, total
