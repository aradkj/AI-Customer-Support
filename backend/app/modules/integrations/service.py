"""Service layer for integrations, pinned-IP webhook dispatch, retries & replay protection."""

import json
import random
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import and_, delete, func, or_, select, update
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
from app.modules.integrations.outbox import sanitize_and_validate_payload
from app.modules.integrations.security import (
    MAX_WEBHOOK_HEADER_LENGTH,
    MIN_WEBHOOK_SECRET_LENGTH,
    compute_webhook_signature,
    create_pinned_http_client,
    decrypt_secret_with_legacy,
    digest_secret,
    encrypt_secret,
    generate_webhook_secret,
    mask_secret_hint,
    parse_previous_keys,
    resolve_and_validate_outbound_webhook_url,
    validate_event_type,
    verify_webhook_signature,
)

_PERMANENT_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ssrf_blocked_webhook_url",
        "ssrf_target_mismatch",
        "invalid_webhook_url",
        "missing_webhook_url",
        "unknown_secret_key_id",
        "invalid_secret_state",
        "secret_tampered",
    }
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _encryption_params() -> tuple[str, str, dict[str, str]]:
    settings = get_settings()
    settings.validate_webhook_encryption_config()
    master = settings.webhook_encryption_key or settings.secret_key
    prev = parse_previous_keys(settings.webhook_encryption_previous_keys)
    return master, settings.webhook_encryption_key_id, prev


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

    def _encrypt_for_org(self, secret: str, *, organization_id: str) -> str:
        master, key_id, _prev = _encryption_params()
        return encrypt_secret(
            secret,
            master_key=master,
            key_id=key_id,
            organization_id=organization_id,
        )

    def _decrypt_for_org(
        self,
        envelope: str,
        *,
        organization_id: str,
        session: Session | None = None,
        inst: IntegrationInstance | None = None,
    ) -> str:
        master, key_id, prev = _encryption_params()
        plaintext, is_legacy = decrypt_secret_with_legacy(
            envelope,
            master_key=master,
            key_id=key_id,
            previous_keys=prev,
            organization_id=organization_id,
        )
        # Lazy compare-and-swap migration: never overwrite a concurrent secret rotation.
        if is_legacy and session is not None and inst is not None:
            new_env = encrypt_secret(
                plaintext,
                master_key=master,
                key_id=key_id,
                organization_id=organization_id,
            )
            now = _utc_now()
            upd = session.execute(
                update(IntegrationInstance)
                .where(
                    IntegrationInstance.id == inst.id,
                    IntegrationInstance.organization_id == organization_id,
                    IntegrationInstance.signing_secret_encrypted == envelope,
                )
                .values(signing_secret_encrypted=new_env, updated_at=now)
                .execution_options(synchronize_session=False)
            )
            if upd.rowcount == 1:  # type: ignore[attr-defined]
                inst.signing_secret_encrypted = new_env
                self._audit.record(
                    session,
                    action="integration.secret_migrated_v1_to_v2",
                    target_type="integration_instance",
                    target_id=inst.id,
                    organization_id=organization_id,
                    outcome=AuditOutcome.SUCCESS,
                    metadata={"new_key_id": key_id, "secret_hint": inst.secret_hint},
                )
                session.flush()
        return plaintext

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
            secret_enc = self._encrypt_for_org(signing_secret, organization_id=organization_id)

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
            inst.signing_secret_encrypted = self._encrypt_for_org(
                signing_secret, organization_id=organization_id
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
        inst.signing_secret_encrypted = self._encrypt_for_org(
            secret_value, organization_id=organization_id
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
        http_client: httpx.Client | None,
        resolve_dns: bool,
        session: Session | None = None,
    ) -> None:
        target = resolve_and_validate_outbound_webhook_url(
            inst.endpoint_url or "", resolve_dns=resolve_dns
        )
        body = json.dumps(
            {
                "event_type": delivery.event_type,
                "payload_version": delivery.payload_version,
                "idempotency_key": delivery.idempotency_key,
                "organization_id": organization_id,
                "data": delivery.payload_json or {},
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        ts = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "X-Webhook-Timestamp": ts,
            "X-Idempotency-Key": delivery.idempotency_key,
        }
        if inst.signing_secret_encrypted:
            raw_secret = self._decrypt_for_org(
                inst.signing_secret_encrypted,
                organization_id=organization_id,
                session=session,
                inst=inst,
            )
            headers["X-Signature-256"] = compute_webhook_signature(
                secret=raw_secret, timestamp=ts, body=body
            )

        max_resp_bytes = get_settings().webhook_max_response_bytes
        client: httpx.Client
        owns_client = False
        if http_client is not None:
            client = http_client
        else:
            client, _backend = create_pinned_http_client(target, timeout=5.0)
            owns_client = True

        status_code: int | None = None
        response_too_large = False
        unsupported_encoding: str | None = None
        try:
            with client.stream("POST", target.url, content=body, headers=headers) as resp:
                status_code = resp.status_code
                encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
                if encoding and encoding != "identity":
                    unsupported_encoding = encoding[:32]
                cl_raw = resp.headers.get("Content-Length")
                if unsupported_encoding is None and cl_raw is not None:
                    try:
                        if int(cl_raw) > max_resp_bytes:
                            response_too_large = True
                    except ValueError:
                        pass
                if unsupported_encoding is None and not response_too_large:
                    if resp.is_stream_consumed:
                        # Pre-buffered test/mock responses (Content-Encoding already verified).
                        if len(resp.content) > max_resp_bytes:
                            response_too_large = True
                    else:
                        received = 0
                        # Use iter_raw() so HTTPX NEVER transparently decompresses gzip/br/deflate.
                        for chunk in resp.iter_raw():
                            received += len(chunk)
                            if received > max_resp_bytes:
                                response_too_large = True
                                break
        finally:
            if owns_client:
                client.close()

        delivery.http_status = status_code
        if unsupported_encoding is not None:
            exhausted = delivery.attempts >= delivery.max_attempts
            delivery.status = "failed"
            delivery.last_error = f"unsupported_content_encoding ({unsupported_encoding})"
            delivery.terminal_failure = exhausted
            delivery.next_retry_at = (
                None if exhausted else self._compute_backoff_at(delivery.attempts)
            )
            inst.last_health_state = "degraded"
            inst.last_error = delivery.last_error
        elif response_too_large:
            exhausted = delivery.attempts >= delivery.max_attempts
            delivery.status = "failed"
            delivery.last_error = f"outbound_response_too_large (limit={max_resp_bytes}B)"
            delivery.terminal_failure = exhausted
            delivery.next_retry_at = (
                None if exhausted else self._compute_backoff_at(delivery.attempts)
            )
            inst.last_health_state = "degraded"
            inst.last_error = delivery.last_error
        elif status_code is not None and 200 <= status_code < 300:
            delivery.status = "delivered"
            delivery.delivered_at = _utc_now()
            delivery.next_retry_at = None
            delivery.last_error = None
            delivery.terminal_failure = False
            inst.last_health_state = "healthy"
            inst.last_error = None
        else:
            code = status_code or 0
            # 4xx (except 408/429) are typically non-retryable client config errors.
            permanent_http = 400 <= code < 500 and code not in {408, 429}
            exhausted = delivery.attempts >= delivery.max_attempts
            delivery.status = "failed"
            delivery.last_error = f"HTTP {code}"
            delivery.terminal_failure = permanent_http or exhausted
            delivery.next_retry_at = (
                None if delivery.terminal_failure else self._compute_backoff_at(delivery.attempts)
            )
            inst.last_health_state = "degraded"
            inst.last_error = delivery.last_error

    def execute_claimed_delivery(
        self,
        session: Session,
        *,
        inst: IntegrationInstance,
        delivery: WebhookDelivery,
        organization_id: str,
        http_client: httpx.Client | None = None,
        resolve_dns: bool = True,
    ) -> WebhookDelivery:
        """Execute delivery for an already-claimed record (shared by worker & manual retry)."""
        # Re-bind transaction-local RLS context (previous commit clears SET LOCAL on PostgreSQL).
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        now = _utc_now()
        try:
            if inst.provider_type == "reference_echo":
                delivery.status = "delivered"
                delivery.http_status = 200
                delivery.delivered_at = now
                delivery.next_retry_at = None
                delivery.last_error = None
                delivery.terminal_failure = False
            else:
                self._attempt_outbound(
                    inst=inst,
                    delivery=delivery,
                    organization_id=organization_id,
                    http_client=http_client,
                    resolve_dns=resolve_dns,
                    session=session,
                )
        except ValidationAppError as exc:
            is_permanent = exc.code in _PERMANENT_ERROR_CODES
            exhausted = delivery.attempts >= delivery.max_attempts
            delivery.status = "failed"
            delivery.last_error = f"{exc.code}: {exc.message}"[:300]
            delivery.terminal_failure = is_permanent or exhausted
            delivery.next_retry_at = (
                None if delivery.terminal_failure else self._compute_backoff_at(delivery.attempts)
            )
            inst.last_health_state = "unhealthy"
            inst.last_error = delivery.last_error[:300]
        except Exception as exc:
            exhausted = delivery.attempts >= delivery.max_attempts
            delivery.status = "failed"
            delivery.last_error = type(exc).__name__
            delivery.terminal_failure = exhausted
            delivery.next_retry_at = (
                None if exhausted else self._compute_backoff_at(delivery.attempts)
            )
            inst.last_health_state = "unhealthy"
            inst.last_error = delivery.last_error
        finally:
            delivery.lease_owner = None
            delivery.lease_expires_at = None
            delivery.updated_at = _utc_now()
            inst.last_checked_at = _utc_now()
        session.flush()
        return delivery

    def dispatch_event(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        event_type: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
        payload_version: str = "v1",
        http_client: httpx.Client | None = None,
        resolve_dns: bool = True,
    ) -> WebhookDelivery:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        clean_event = validate_event_type(event_type)
        clean_payload = sanitize_and_validate_payload(payload)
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

        now = _utc_now()
        delivery = WebhookDelivery(
            organization_id=organization_id,
            integration_id=inst.id,
            event_type=clean_event,
            idempotency_key=idem_key,
            payload_json=clean_payload,
            payload_version=payload_version,
            status="pending",
            attempts=0,
            max_attempts=get_settings().webhook_max_attempts,
            terminal_failure=False,
            next_retry_at=now,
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
            delivery.terminal_failure = True
            delivery.next_retry_at = None
            delivery.last_error = "Integration is disabled."
            session.flush()
            session.commit()
            return delivery

        # Persist original payload before external dispatch.
        delivery.status = "processing"
        delivery.attempts = 1
        delivery.last_attempt_at = now
        delivery.lease_owner = "api-inline"
        delivery.lease_expires_at = now + timedelta(seconds=get_settings().webhook_lease_seconds)
        session.flush()
        session.commit()

        self.execute_claimed_delivery(
            session,
            inst=inst,
            delivery=delivery,
            organization_id=organization_id,
            http_client=http_client,
            resolve_dns=resolve_dns,
        )
        session.commit()
        return delivery

    def retry_delivery(
        self,
        session: Session,
        *,
        organization_id: str,
        integration_id: str,
        delivery_id: str,
        actor: User | None = None,
        force: bool = False,
        http_client: httpx.Client | None = None,
        resolve_dns: bool = True,
    ) -> WebhookDelivery:
        """Atomically claim and retry a failed delivery using the EXACT original payload.

        Respects ``next_retry_at``, ``max_attempts``, ``terminal_failure``, and enabled status.
        Set ``force=True`` only via the dedicated permission-controlled force-retry endpoint.
        """
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        inst = self.get_instance(
            session, organization_id=organization_id, integration_id=integration_id
        )
        if inst.status != "active":
            raise ConflictError(
                "Integration is disabled and cannot retry deliveries.",
                code="integration_disabled",
            )

        now = _utc_now()
        conditions = [
            WebhookDelivery.id == delivery_id,
            WebhookDelivery.organization_id == organization_id,
            WebhookDelivery.integration_id == integration_id,
            WebhookDelivery.status == "failed",
            WebhookDelivery.attempts < WebhookDelivery.max_attempts,
            WebhookDelivery.terminal_failure.is_(False),
        ]
        if not force:
            conditions.append(
                or_(
                    WebhookDelivery.next_retry_at.is_(None),
                    WebhookDelivery.next_retry_at <= now,
                )
            )

        # Atomic conditional claim prevents two workers/operators double-delivering.
        claim = session.execute(
            update(WebhookDelivery)
            .where(and_(*conditions))
            .values(
                status="processing",
                attempts=WebhookDelivery.attempts + 1,
                lease_owner=f"manual:{actor.id}" if actor else "manual",
                lease_expires_at=now + timedelta(seconds=get_settings().webhook_lease_seconds),
                last_attempt_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if claim.rowcount != 1:  # type: ignore[attr-defined]
            raise ConflictError(
                "Delivery is not eligible for retry (delivered, processing, terminal, "
                "max attempts reached, or next_retry_at is in the future).",
                code="delivery_not_retryable",
            )
        delivery = session.get(WebhookDelivery, delivery_id)
        if delivery is None:
            raise NotFoundError("Delivery not found.", code="delivery_not_found")
        session.refresh(delivery)

        if force:
            self._audit.record(
                session,
                action="integration.delivery_force_retried",
                target_type="webhook_delivery",
                target_id=delivery.id,
                organization_id=organization_id,
                actor_user_id=actor.id if actor else None,
                actor_email=actor.email if actor else None,
                outcome=AuditOutcome.SUCCESS,
                metadata={
                    "integration_id": integration_id,
                    "event_type": delivery.event_type,
                    "attempt": delivery.attempts,
                },
            )
        session.commit()

        self.execute_claimed_delivery(
            session,
            inst=inst,
            delivery=delivery,
            organization_id=organization_id,
            http_client=http_client,
            resolve_dns=resolve_dns,
        )
        session.commit()
        return delivery

    def get_delivery_metrics(self, session: Session, *, organization_id: str) -> dict[str, int]:
        """Return bounded, tenant-safe webhook delivery operational counts."""
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        now = _utc_now()
        rows = session.execute(
            select(WebhookDelivery.status, func.count(WebhookDelivery.id))
            .where(WebhookDelivery.organization_id == organization_id)
            .group_by(WebhookDelivery.status)
        ).all()
        by_status = {str(s): int(c) for s, c in rows}

        due_retries = int(
            session.execute(
                select(func.count(WebhookDelivery.id)).where(
                    WebhookDelivery.organization_id == organization_id,
                    WebhookDelivery.status.in_(("pending", "failed")),
                    WebhookDelivery.terminal_failure.is_(False),
                    WebhookDelivery.attempts < WebhookDelivery.max_attempts,
                    or_(
                        WebhookDelivery.next_retry_at.is_(None),
                        WebhookDelivery.next_retry_at <= now,
                    ),
                )
            ).scalar_one()
        )
        terminal_failures = int(
            session.execute(
                select(func.count(WebhookDelivery.id)).where(
                    WebhookDelivery.organization_id == organization_id,
                    WebhookDelivery.terminal_failure.is_(True),
                )
            ).scalar_one()
        )
        expired_leases = int(
            session.execute(
                select(func.count(WebhookDelivery.id)).where(
                    WebhookDelivery.organization_id == organization_id,
                    WebhookDelivery.status == "processing",
                    WebhookDelivery.lease_expires_at.is_not(None),
                    WebhookDelivery.lease_expires_at < now,
                )
            ).scalar_one()
        )
        return {
            "pending": by_status.get("pending", 0),
            "processing": by_status.get("processing", 0),
            "delivered": by_status.get("delivered", 0),
            "failed": by_status.get("failed", 0),
            "skipped": by_status.get("skipped", 0),
            "due_retries": due_retries,
            "terminal_failures": terminal_failures,
            "expired_leases": expired_leases,
        }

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
