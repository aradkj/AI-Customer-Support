"""Service layer for integrations, webhook dispatch, replay protection & health checks."""

import json
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, UnauthorizedError, ValidationAppError
from app.core.tenant import apply_db_tenant_context
from app.core.types import AuditOutcome
from app.modules.audit.service import AuditService
from app.modules.auth.models import User
from app.modules.integrations.models import (
    IntegrationInstance,
    WebhookDelivery,
    WebhookReplayNonce,
)
from app.modules.integrations.security import (
    compute_webhook_signature,
    digest_secret,
    mask_secret_hint,
    validate_outbound_webhook_url,
    verify_webhook_signature,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class IntegrationService:
    """Tenant-isolated integration lifecycle & secure webhook dispatch service."""

    def __init__(self, *, audit_service: AuditService | None = None) -> None:
        self._audit = audit_service or AuditService()

    def get_instance(
        self, session: Session, *, organization_id: str, integration_id: str
    ) -> IntegrationInstance:
        row = session.execute(
            select(IntegrationInstance).where(
                IntegrationInstance.id == integration_id,
                IntegrationInstance.organization_id == organization_id,
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("Integration not found.", code="integration_not_found")
        return row

    def create_instance(
        self,
        session: Session,
        *,
        organization_id: str,
        actor: User,
        provider_type: str,
        name: str,
        endpoint_url: str | None,
        signing_secret: str | None,
        subscribed_events: list[str],
        config: dict[str, Any],
        resolve_dns: bool = True,
    ) -> IntegrationInstance:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        validated_url: str | None = None
        if provider_type == "webhook":
            if not endpoint_url:
                raise ValidationAppError(
                    "Webhook integration requires endpoint_url.",
                    code="missing_webhook_url",
                )
            validated_url = validate_outbound_webhook_url(endpoint_url, resolve_dns=resolve_dns)

        secret_hint = mask_secret_hint(signing_secret) if signing_secret else None
        secret_digest = digest_secret(signing_secret) if signing_secret else None

        inst = IntegrationInstance(
            organization_id=organization_id,
            provider_type=provider_type,
            name=name.strip(),
            status="active",
            endpoint_url=validated_url,
            secret_hint=secret_hint,
            signing_secret_digest=secret_digest,
            subscribed_events_json=list(subscribed_events),
            config_json=dict(config),
            last_health_state="healthy" if provider_type == "reference_echo" else "unknown",
            created_by_user_id=actor.id,
        )
        session.add(inst)
        session.flush()
        self._audit.record(
            session,
            action="integration.created",
            target_type="integration_instance",
            target_id=inst.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"provider_type": provider_type, "name": inst.name},
        )
        session.flush()
        session.commit()
        return inst

    def update_instance(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        actor: User,
        name: str | None = None,
        status: str | None = None,
        endpoint_url: str | None = None,
        signing_secret: str | None = None,
        subscribed_events: list[str] | None = None,
        config: dict[str, Any] | None = None,
        resolve_dns: bool = True,
    ) -> IntegrationInstance:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        if name is not None:
            inst.name = name.strip()
        if status is not None:
            inst.status = status
        if endpoint_url is not None:
            inst.endpoint_url = (
                validate_outbound_webhook_url(endpoint_url, resolve_dns=resolve_dns)
                if inst.provider_type == "webhook"
                else endpoint_url
            )
        if signing_secret is not None:
            inst.secret_hint = mask_secret_hint(signing_secret)
            inst.signing_secret_digest = digest_secret(signing_secret)
        if subscribed_events is not None:
            inst.subscribed_events_json = list(subscribed_events)
        if config is not None:
            inst.config_json = dict(config)
        self._audit.record(
            session,
            action="integration.updated",
            target_type="integration_instance",
            target_id=inst.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"status": inst.status, "secret_rotated": signing_secret is not None},
        )
        session.flush()
        session.commit()
        return inst

    def delete_instance(
        self, session: Session, *, organization_id: str, integration_id: str, actor: User
    ) -> None:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        inst_id = inst.id
        inst_type = inst.provider_type
        session.delete(inst)
        self._audit.record(
            session,
            action="integration.deleted",
            target_type="integration_instance",
            target_id=inst_id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"provider_type": inst_type},
        )
        session.flush()
        session.commit()

    def check_health(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        resolve_dns: bool = True,
    ) -> IntegrationInstance:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        now = _utc_now()
        if inst.provider_type == "reference_echo":
            inst.last_health_state = "healthy" if inst.status == "active" else "degraded"
            inst.last_error = None
        elif inst.endpoint_url:
            try:
                validate_outbound_webhook_url(inst.endpoint_url, resolve_dns=resolve_dns)
                inst.last_health_state = "unknown"
                inst.last_error = "Live outbound ping not executed; endpoint passed SSRF check."
            except ValidationAppError as exc:
                inst.last_health_state = "unhealthy"
                inst.last_error = exc.message[:300]
        else:
            inst.last_health_state = "unhealthy"
            inst.last_error = "Missing endpoint_url."
        inst.last_checked_at = now
        session.flush()
        session.commit()
        return inst

    def dispatch_event(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        event_type: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
        signing_secret: str | None = None,
        http_client: httpx.Client | None = None,
        resolve_dns: bool = True,
    ) -> WebhookDelivery:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        idem_key = idempotency_key or str(uuid.uuid4())
        existing = session.execute(
            select(WebhookDelivery).where(
                WebhookDelivery.organization_id == organization_id,
                WebhookDelivery.integration_id == inst.id,
                WebhookDelivery.idempotency_key == idem_key,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

        delivery = WebhookDelivery(
            organization_id=organization_id,
            integration_id=inst.id,
            event_type=event_type,
            idempotency_key=idem_key,
            status="pending",
            attempts=0,
        )
        session.add(delivery)
        session.flush()

        if inst.status != "active":
            delivery.status = "skipped"
            delivery.last_error = "Integration is disabled."
            session.flush()
            session.commit()
            return delivery

        if inst.provider_type == "reference_echo":
            delivery.status = "delivered"
            delivery.attempts = 1
            delivery.http_status = 200
            session.flush()
            session.commit()
            return delivery

        # Outbound webhook dispatch with SSRF re-validation & bounded single attempt.
        try:
            url = validate_outbound_webhook_url(inst.endpoint_url or "", resolve_dns=resolve_dns)
            body = json.dumps(
                {"event_type": event_type, "organization_id": organization_id, "data": payload}
            ).encode("utf-8")
            ts = str(int(time.time()))
            headers = {
                "Content-Type": "application/json",
                "X-Webhook-Timestamp": ts,
                "X-Idempotency-Key": idem_key,
            }
            if signing_secret:
                headers["X-Signature-256"] = compute_webhook_signature(
                    secret=signing_secret, timestamp=ts, body=body
                )
            delivery.attempts = 1
            client = http_client or httpx.Client(timeout=5.0, follow_redirects=False)
            try:
                resp = client.post(url, content=body, headers=headers)
            finally:
                if http_client is None:
                    client.close()
            delivery.http_status = resp.status_code
            if 200 <= resp.status_code < 300:
                delivery.status = "delivered"
                inst.last_health_state = "healthy"
                inst.last_error = None
            else:
                delivery.status = "failed"
                delivery.last_error = f"HTTP {resp.status_code}"
                inst.last_health_state = "degraded"
                inst.last_error = delivery.last_error
        except Exception as exc:
            delivery.status = "failed"
            delivery.last_error = type(exc).__name__
            inst.last_health_state = "unhealthy"
            inst.last_error = delivery.last_error

        inst.last_checked_at = _utc_now()
        session.flush()
        session.commit()
        return delivery

    def verify_and_record_inbound(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        shared_secret: str,
        timestamp: str,
        signature: str,
        nonce: str,
        body: bytes,
    ) -> dict[str, Any]:
        """Verify HMAC signature, timestamp freshness, and replay nonce for inbound webhooks."""
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        if (
            not inst.signing_secret_digest
            or digest_secret(shared_secret) != inst.signing_secret_digest
        ):
            raise UnauthorizedError("Invalid webhook credentials.", code="webhook_auth_failed")
        if not verify_webhook_signature(
            secret=shared_secret,
            timestamp=timestamp,
            body=body,
            provided_signature=signature,
        ):
            raise UnauthorizedError(
                "Invalid or expired webhook signature.", code="webhook_signature_invalid"
            )

        if not nonce or len(nonce) > 128:
            raise ValidationAppError("Invalid webhook nonce.", code="invalid_webhook_nonce")

        session.add(
            WebhookReplayNonce(
                organization_id=organization_id,
                integration_id=inst.id,
                nonce=nonce,
            )
        )
        try:
            session.flush()
        except IntegrityError as exc:
            session.rollback()
            raise ConflictError(
                "Duplicate webhook replay detected.",
                code="webhook_replay_detected",
            ) from exc

        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            session.rollback()
            raise ValidationAppError(
                "Invalid JSON webhook payload.", code="invalid_webhook_payload"
            ) from exc

        event_type = str(parsed.get("event_type") or "inbound.event")[:80]
        self._audit.record(
            session,
            action="integration.inbound_received",
            target_type="integration_instance",
            target_id=inst.id,
            organization_id=organization_id,
            outcome=AuditOutcome.SUCCESS,
            metadata={"event_type": event_type, "nonce": nonce[:32]},
        )
        session.flush()
        session.commit()
        return {"accepted": True, "nonce": nonce, "event_type": event_type}
