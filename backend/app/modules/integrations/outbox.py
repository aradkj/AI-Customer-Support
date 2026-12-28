"""Transactional webhook outbox enqueue helpers with internal-note & secret protection."""

import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ValidationAppError
from app.modules.integrations.models import IntegrationInstance, WebhookDelivery
from app.modules.integrations.security import validate_event_type

logger = logging.getLogger(__name__)

# Explicit allowlist of business events permitted for external webhook delivery.
# Internal notes (``ticket.internal_note_added``) are intentionally excluded.
EXTERNAL_TICKET_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "ticket.created",
        "ticket.assigned",
        "ticket.status_changed",
        "ticket.priority_changed",
        "ticket.operator_reply_added",
        "ticket.customer_reply_added",
        "ticket.resolved",
        "ticket.closed",
        "ticket.reopened",
    }
)

FORBIDDEN_EXTERNAL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "ticket.internal_note_added",
    }
)

_FORBIDDEN_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "signing_secret",
        "signing_secret_encrypted",
        "signing_secret_digest",
        "authorization",
        "password",
        "access_token",
        "refresh_token",
        "internal_note",
        "internal_note_content",
    }
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def sanitize_and_validate_payload(
    payload: dict[str, Any], *, max_bytes: int | None = None
) -> dict[str, Any]:
    """Ensure outbound payload contains no secret/internal-note keys and fits size limit."""
    limit = max_bytes if max_bytes is not None else get_settings().webhook_max_payload_bytes
    for key in payload:
        if key.strip().lower() in _FORBIDDEN_PAYLOAD_KEYS:
            raise ValidationAppError(
                f"Outbound webhook payload must not contain forbidden key '{key}'.",
                code="forbidden_webhook_payload_key",
            )
    try:
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValidationAppError(
            "Outbound webhook payload must be JSON-serializable.",
            code="invalid_webhook_payload",
        ) from exc
    if len(serialized) > limit:
        raise ValidationAppError(
            f"Outbound webhook payload exceeds maximum size of {limit} bytes.",
            code="webhook_payload_too_large",
        )
    # Round-trip through canonical JSON so persisted dict is deterministic & JSON-safe.
    return json.loads(serialized.decode("utf-8"))  # type: ignore[no-any-return]


def enqueue_org_event(
    session: Session,
    *,
    organization_id: str,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str,
    payload_version: str = "v1",
) -> list[WebhookDelivery]:
    """Persist durable outbox deliveries for active subscribed integrations in the SAME tx.

    Caller MUST NOT commit before invoking this helper so business state and outbox
    records commit or roll back atomically. Does NOT perform any network I/O.
    """
    clean_event = validate_event_type(event_type)
    if clean_event in FORBIDDEN_EXTERNAL_EVENT_TYPES:
        logger.debug("Skipping external outbox enqueue for internal-only event %s", clean_event)
        return []

    clean_payload = sanitize_and_validate_payload(payload)
    now = _utc_now()
    max_attempts = get_settings().webhook_max_attempts

    integrations = (
        session.execute(
            select(IntegrationInstance).where(
                IntegrationInstance.organization_id == organization_id,
                IntegrationInstance.status == "active",
            )
        )
        .scalars()
        .all()
    )

    enqueued: list[WebhookDelivery] = []
    for inst in integrations:
        subscribed = inst.subscribed_events_json or []
        if clean_event not in subscribed:
            continue
        existing = session.execute(
            select(WebhookDelivery.id).where(
                WebhookDelivery.organization_id == organization_id,
                WebhookDelivery.integration_id == inst.id,
                WebhookDelivery.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()
        if existing is not None:
            continue

        delivery = WebhookDelivery(
            organization_id=organization_id,
            integration_id=inst.id,
            event_type=clean_event,
            idempotency_key=idempotency_key,
            payload_json=clean_payload,
            payload_version=payload_version,
            status="pending",
            attempts=0,
            max_attempts=max_attempts,
            terminal_failure=False,
            next_retry_at=now,
        )
        session.add(delivery)
        enqueued.append(delivery)

    if enqueued:
        session.flush()
    return enqueued
