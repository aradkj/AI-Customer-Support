"""Service layer for integrations, pinned-IP webhook dispatch, retries & replay protection."""

import json
import random
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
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
    MAX_WEBHOOK_HEADER_LENGTH,
    MIN_WEBHOOK_SECRET_LENGTH,
    compute_webhook_signature,
    create_pinned_http_client,
    decrypt_secret,
    digest_secret,
    encrypt_secret,
    generate_webhook_secret,
    mask_secret_hint,
    resolve_and_validate_outbound_webhook_url,
    validate_event_type,
    verify_webhook_signature,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _encryption_master_key() -> str:
    settings = get_settings()
    return settings.webhook_encryption_key or settings.secret_key


class IntegrationService:
    """Tenant-isolated integration lifecycle & secure pinned-IP webhook dispatch service."""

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

    def _validate_secret_policy(self, secret: str) -> None:
        if len(secret.strip()) < MIN_WEBHOOK_SECRET_LENGTH:
            raise ValidationAppError(
                f"Webhook signing secret must be at least {MIN_WEBHOOK_SECRET_LENGTH} characters.",
                code="weak_webhook_secret",
            )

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
            validated_url = resolve_and_validate_outbound_webhook_url(
                endpoint_url, resolve_dns=resolve_dns
            ).url

        validated_events = [validate_event_type(e) for e in subscribed_events]
        secret_hint: str | None = None
        secret_digest: str | None = None
        secret_enc: str | None = None
        if signing_secret is not None:
            self._validate_secret_policy(signing_secret)
            secret_hint = mask_secret_hint(signing_secret)
            secret_digest = digest_secret(signing_secret)
            secret_enc = encrypt_secret(signing_secret, master_key=_encryption_master_key())

        inst = IntegrationInstance(
            organization_id=organization_id,
            provider_type=provider_type,
            name=name.strip(),
            status="active",
            endpoint_url=validated_url,
            secret_hint=secret_hint,
            signing_secret_digest=secret_digest,
            signing_secret_encrypted=secret_enc,
            subscribed_events_json=validated_events,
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
                resolve_and_validate_outbound_webhook_url(endpoint_url, resolve_dns=resolve_dns).url
                if inst.provider_type == "webhook"
                else endpoint_url
            )
        if signing_secret is not None:
            self._validate_secret_policy(signing_secret)
            inst.secret_hint = mask_secret_hint(signing_secret)
            inst.signing_secret_digest = digest_secret(signing_secret)
            inst.signing_secret_encrypted = encrypt_secret(
                signing_secret, master_key=_encryption_master_key()
            )
        if subscribed_events is not None:
            inst.subscribed_events_json = [validate_event_type(e) for e in subscribed_events]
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

    def rotate_secret(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        actor: User,
        new_secret: str | None = None,
    ) -> tuple[IntegrationInstance, str]:
        """Rotate signing secret (returns generated plaintext secret ONCE on rotation)."""
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        secret_value = new_secret if new_secret is not None else generate_webhook_secret()
        self._validate_secret_policy(secret_value)
        inst.secret_hint = mask_secret_hint(secret_value)
        inst.signing_secret_digest = digest_secret(secret_value)
        inst.signing_secret_encrypted = encrypt_secret(
            secret_value, master_key=_encryption_master_key()
        )
        self._audit.record(
            session,
            action="integration.secret_rotated",
            target_type="integration_instance",
            target_id=inst.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"secret_hint": inst.secret_hint},
        )
        session.flush()
        session.commit()
        return inst, secret_value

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
                resolve_and_validate_outbound_webhook_url(
                    inst.endpoint_url, resolve_dns=resolve_dns
                )
                inst.last_health_state = "unknown"
                inst.last_error = (
                    "Live outbound ping not executed; endpoint passed SSRF validation."
                )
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

    def _compute_backoff_at(self, attempts: int) -> datetime:
        base = min(300.0, float(2**attempts) * 5.0)
        jitter = random.uniform(0.0, min(5.0, base * 0.25))  # noqa: S311
        return _utc_now() + timedelta(seconds=base + jitter)

    def _attempt_outbound(
        self,
        *,
        inst: IntegrationInstance,
        delivery: WebhookDelivery,
        organization_id: str,
        payload: dict[str, Any],
        http_client: httpx.Client | None,
        resolve_dns: bool,
    ) -> None:
        target = resolve_and_validate_outbound_webhook_url(
            inst.endpoint_url or "", resolve_dns=resolve_dns
        )
        body = json.dumps(
            {
                "event_type": delivery.event_type,
                "organization_id": organization_id,
                "data": payload,
            }
        ).encode("utf-8")
        ts = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "X-Webhook-Timestamp": ts,
            "X-Idempotency-Key": delivery.idempotency_key,
        }
        if inst.signing_secret_encrypted:
            raw_secret = decrypt_secret(
                inst.signing_secret_encrypted, master_key=_encryption_master_key()
            )
            headers["X-Signature-256"] = compute_webhook_signature(
                secret=raw_secret, timestamp=ts, body=body
            )

        if http_client is not None:
            resp = http_client.post(target.url, content=body, headers=headers)
        else:
            client, _backend = create_pinned_http_client(target, timeout=5.0)
            try:
                resp = client.post(target.url, content=body, headers=headers)
            finally:
                client.close()

        delivery.http_status = resp.status_code
        if 200 <= resp.status_code < 300:
            delivery.status = "delivered"
            delivery.delivered_at = _utc_now()
            delivery.next_retry_at = None
            delivery.last_error = None
            inst.last_health_state = "healthy"
            inst.last_error = None
        else:
            delivery.status = "failed"
            delivery.last_error = f"HTTP {resp.status_code}"
            delivery.next_retry_at = (
                self._compute_backoff_at(delivery.attempts)
                if delivery.attempts < delivery.max_attempts
                else None
            )
            inst.last_health_state = "degraded"
            inst.last_error = delivery.last_error

    def dispatch_event(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        event_type: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
        http_client: httpx.Client | None = None,
        resolve_dns: bool = True,
    ) -> WebhookDelivery:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        clean_event = validate_event_type(event_type)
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
            event_type=clean_event,
            idempotency_key=idem_key,
            status="pending",
            attempts=0,
            max_attempts=get_settings().webhook_max_attempts,
        )
        session.add(delivery)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
            winner = session.execute(
                select(WebhookDelivery).where(
                    WebhookDelivery.organization_id == organization_id,
                    WebhookDelivery.integration_id == integration_id,
                    WebhookDelivery.idempotency_key == idem_key,
                )
            ).scalar_one_or_none()
            if winner is not None:
                return winner
            raise

        if inst.status != "active":
            delivery.status = "skipped"
            delivery.last_error = "Integration is disabled."
            session.flush()
            session.commit()
            return delivery

        delivery.attempts = 1
        if inst.provider_type == "reference_echo":
            delivery.status = "delivered"
            delivery.http_status = 200
            delivery.delivered_at = _utc_now()
            session.flush()
            session.commit()
            return delivery

        try:
            self._attempt_outbound(
                inst=inst,
                delivery=delivery,
                organization_id=organization_id,
                payload=payload,
                http_client=http_client,
                resolve_dns=resolve_dns,
            )
        except Exception as exc:
            delivery.status = "failed"
            delivery.last_error = type(exc).__name__
            delivery.next_retry_at = (
                self._compute_backoff_at(delivery.attempts)
                if delivery.attempts < delivery.max_attempts
                else None
            )
            inst.last_health_state = "unhealthy"
            inst.last_error = delivery.last_error

        inst.last_checked_at = _utc_now()
        session.flush()
        session.commit()
        return delivery

    def retry_delivery(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        delivery_id: str,
        http_client: httpx.Client | None = None,
        resolve_dns: bool = True,
    ) -> WebhookDelivery:
        """Atomically claim and retry a failed delivery (respects max_attempts)."""
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        # Atomic conditional claim prevents two workers double-delivering simultaneously.
        claim = session.execute(
            update(WebhookDelivery)
            .where(
                WebhookDelivery.id == delivery_id,
                WebhookDelivery.organization_id == organization_id,
                WebhookDelivery.integration_id == integration_id,
                WebhookDelivery.status == "failed",
                WebhookDelivery.attempts < WebhookDelivery.max_attempts,
            )
            .values(
                status="pending",
                attempts=WebhookDelivery.attempts + 1,
                updated_at=_utc_now(),
            )
            .execution_options(synchronize_session=False)
        )
        if claim.rowcount != 1:  # type: ignore[attr-defined]
            raise ConflictError(
                "Delivery is not eligible for retry (already delivered, pending, or max attempts).",
                code="delivery_not_retryable",
            )
        delivery = session.get(WebhookDelivery, delivery_id)
        if delivery is None:
            raise NotFoundError("Delivery not found.", code="delivery_not_found")
        session.refresh(delivery)

        if inst.provider_type == "reference_echo":
            delivery.status = "delivered"
            delivery.http_status = 200
            delivery.delivered_at = _utc_now()
            delivery.next_retry_at = None
            delivery.last_error = None
        else:
            try:
                self._attempt_outbound(
                    inst=inst,
                    delivery=delivery,
                    organization_id=organization_id,
                    payload={"retry": True},
                    http_client=http_client,
                    resolve_dns=resolve_dns,
                )
            except Exception as exc:
                delivery.status = "failed"
                delivery.last_error = type(exc).__name__
                delivery.next_retry_at = (
                    self._compute_backoff_at(delivery.attempts)
                    if delivery.attempts < delivery.max_attempts
                    else None
                )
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
        """Verify HMAC signature, status, timestamp, replay nonce & JSON payload."""
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        for hdr in (shared_secret, timestamp, signature, nonce):
            if len(hdr) > MAX_WEBHOOK_HEADER_LENGTH:
                raise ValidationAppError(
                    "Webhook header exceeds max length.", code="header_too_long"
                )

        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        if inst.status != "active":
            raise ConflictError(
                "Integration is disabled and cannot accept inbound webhooks.",
                code="integration_disabled",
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
                "Invalid or expired webhook signature.",
                code="webhook_signature_invalid",
            )
        if not nonce or len(nonce) > 128:
            raise ValidationAppError("Invalid webhook nonce.", code="invalid_webhook_nonce")

        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationAppError(
                "Invalid JSON webhook payload.", code="invalid_webhook_payload"
            ) from exc
        if not isinstance(parsed, dict):
            raise ValidationAppError(
                "Webhook payload must be a JSON object.", code="invalid_webhook_payload"
            )
        event_type = validate_event_type(str(parsed.get("event_type") or "inbound.event"))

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

    def prune_expired_nonces(
        self, session: Session, *, organization_id: str, max_age_seconds: int = 86400
    ) -> int:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        cutoff = _utc_now() - timedelta(seconds=max_age_seconds)
        res = session.execute(
            delete(WebhookReplayNonce).where(
                WebhookReplayNonce.organization_id == organization_id,
                WebhookReplayNonce.received_at < cutoff,
            )
        )
        session.commit()
        return int(res.rowcount or 0)  # type: ignore[attr-defined]
