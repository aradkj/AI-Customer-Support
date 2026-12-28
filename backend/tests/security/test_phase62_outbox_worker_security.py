"""Phase 6.2 tests: durable outbox, exact retry payload, worker, SSRF CGNAT, AES-256-GCM & SSE."""

import json
import socket
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationAppError
from app.core.tenant import apply_db_tenant_context
from app.core.types import TicketMessageType, TicketPriority, TicketStatus
from app.modules.audit.models import AuditEvent
from app.modules.auth.models import User
from app.modules.integrations.models import IntegrationInstance, WebhookDelivery
from app.modules.integrations.outbox import enqueue_org_event, sanitize_and_validate_payload
from app.modules.integrations.security import (
    PinnedIPNetworkBackend,
    create_pinned_http_client,
    decrypt_secret,
    encrypt_secret,
    generate_webhook_secret,
    parse_previous_keys,
    resolve_and_validate_outbound_webhook_url,
)
from app.modules.integrations.service import IntegrationService
from app.modules.integrations.worker import WebhookDeliveryWorker
from app.modules.tickets.service import TicketService
from tests.conftest import auth_headers, create_org, register_and_login


class _RecordingBackend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ):
        self.calls.append((host, port))
        raise RuntimeError("connected_ok")

    def connect_unix_socket(self, path: str, timeout: float | None = None, socket_options=None):
        raise RuntimeError("unix_blocked")

    def sleep(self, seconds: float) -> None:
        pass


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_ip",
    [
        "100.64.0.1",  # RFC 6598 CGNAT shared address space
        "100.127.255.254",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "127.0.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "fc00::1",
        "fd12:3456:789a::1",
        "fe80::1",
        "::ffff:100.64.0.1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.5",
    ],
)
def test_ssrf_rejects_all_non_global_ips_including_cgnat(bad_ip: str) -> None:
    host = f"[{bad_ip}]" if ":" in bad_ip else bad_ip
    with pytest.raises(ValidationAppError):
        resolve_and_validate_outbound_webhook_url(f"https://{host}/webhook", resolve_dns=False)


@pytest.mark.unit
def test_pinned_backend_rejects_unexpected_host_or_port_and_disables_redirects() -> None:
    answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with patch("socket.getaddrinfo", return_value=answers):
        target = resolve_and_validate_outbound_webhook_url("https://hooks.example.com./wh")

    inner = _RecordingBackend()
    pinned = PinnedIPNetworkBackend(target, inner=inner)  # type: ignore[arg-type]

    with pytest.raises(ValidationAppError) as exc_host:
        pinned.connect_tcp("evil.example.com", 443)
    assert exc_host.value.code == "ssrf_target_mismatch"

    with pytest.raises(ValidationAppError) as exc_port:
        pinned.connect_tcp("hooks.example.com", 8443)
    assert exc_port.value.code == "ssrf_target_mismatch"

    # Matching host & port connects strictly to pinned IP
    with pytest.raises(RuntimeError, match="connected_ok"):
        pinned.connect_tcp("hooks.example.com.", 443)
    assert inner.calls == [("93.184.216.34", 443)]

    client, _ = create_pinned_http_client(target, timeout=3.0)
    try:
        assert client.follow_redirects is False
        assert client.trust_env is False
    finally:
        client.close()


@pytest.mark.unit
def test_aes256gcm_secret_encryption_rotation_aad_and_prod_safety() -> None:
    k1 = "master-key-v1-at-least-32-characters-long"
    k2 = "master-key-v2-at-least-32-characters-long"
    secret = generate_webhook_secret()

    env_v1 = encrypt_secret(secret, master_key=k1, key_id="k1", organization_id="org-1")
    assert env_v1.startswith("v2:k1:")
    assert secret not in env_v1
    assert decrypt_secret(env_v1, master_key=k1, key_id="k1", organization_id="org-1") == secret

    # AAD binds organization_id — cross-org decryption MUST fail
    with pytest.raises(ValidationAppError) as exc_aad:
        decrypt_secret(env_v1, master_key=k1, key_id="k1", organization_id="org-2")
    assert exc_aad.value.code == "secret_tampered"

    # Wrong key fails closed
    with pytest.raises(ValidationAppError):
        decrypt_secret(env_v1, master_key=k2, key_id="k1", organization_id="org-1")

    # Rotation via previous_keys keeps older envelopes readable while new ones use k2
    prev = parse_previous_keys(f"k1:{k1}")
    assert (
        decrypt_secret(
            env_v1,
            master_key=k2,
            key_id="k2",
            previous_keys=prev,
            organization_id="org-1",
        )
        == secret
    )
    env_v2 = encrypt_secret(secret, master_key=k2, key_id="k2", organization_id="org-1")
    assert env_v2.startswith("v2:k2:")

    # Legacy v1 envelopes are rejected
    with pytest.raises(ValidationAppError):
        decrypt_secret("v1:aaa:bbb:ccc", master_key=k1, organization_id="org-1")

    # Production MUST fail fast without dedicated WEBHOOK_ENCRYPTION_KEY
    with pytest.raises(ValueError, match="WEBHOOK_ENCRYPTION_KEY"):
        Settings(
            app_env="production",
            secret_key="strong-prod-secret-key-at-least-32-bytes-long",
            webhook_encryption_key="",
        ).validate_production_safety()


@pytest.mark.unit
def test_outbox_payload_sanitization_blocks_secrets_and_oversized() -> None:
    with pytest.raises(ValidationAppError) as exc_sec:
        sanitize_and_validate_payload({"signing_secret": "leak"})
    assert exc_sec.value.code == "forbidden_webhook_payload_key"

    with pytest.raises(ValidationAppError) as exc_note:
        sanitize_and_validate_payload({"internal_note_content": "secret note"})
    assert exc_note.value.code == "forbidden_webhook_payload_key"

    with pytest.raises(ValidationAppError) as exc_big:
        sanitize_and_validate_payload({"pad": "x" * 2048}, max_bytes=1024)
    assert exc_big.value.code == "webhook_payload_too_large"


@pytest.mark.integration
def test_retry_sends_exact_original_payload_and_enforces_next_retry_at(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="p62-retry@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P62 Retry Org", slug="p62-retry-org")
    org_id = str(org["id"])
    secret = generate_webhook_secret()

    res = client.post(
        f"/api/v1/organizations/{org_id}/integrations",
        headers=auth_headers(tok),
        json={
            "provider_type": "webhook",
            "name": "Exact Payload Hook",
            "endpoint_url": "https://93.184.216.34/hook",
            "signing_secret": secret,
            "subscribed_events": ["ticket.created"],
        },
    )
    assert res.status_code == 201
    wh_id = str(res.json()["id"])

    received_bodies: list[dict] = []
    received_idem_keys: list[str] = []

    def fail_handler(req: httpx.Request) -> httpx.Response:
        received_bodies.append(json.loads(req.content.decode("utf-8")))
        received_idem_keys.append(req.headers["X-Idempotency-Key"])
        return httpx.Response(503, text="unavailable")

    def ok_handler(req: httpx.Request) -> httpx.Response:
        received_bodies.append(json.loads(req.content.decode("utf-8")))
        received_idem_keys.append(req.headers["X-Idempotency-Key"])
        return httpx.Response(200, text="ok")

    svc = IntegrationService()
    original_payload = {"ticket_id": "t-123", "ticket_number": "SUP-000042", "priority": "high"}
    d = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload=original_payload,
        idempotency_key="idem-exact-1",
        http_client=httpx.Client(transport=httpx.MockTransport(fail_handler)),
        resolve_dns=False,
    )
    assert d.status == "failed"
    assert d.attempts == 1
    assert d.payload_json == original_payload
    assert d.payload_version == "v1"
    assert d.next_retry_at is not None

    # Early retry BEFORE next_retry_at MUST be rejected
    with pytest.raises(ConflictError):
        svc.retry_delivery(
            db_session,
            organization_id=org_id,
            integration_id=wh_id,
            delivery_id=d.id,
            http_client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
            resolve_dns=False,
        )

    # Make due and retry -> EXACT original payload & idempotency key MUST be transmitted
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    d.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()

    d2 = svc.retry_delivery(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        delivery_id=d.id,
        http_client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
        resolve_dns=False,
    )
    assert d2.status == "delivered"
    assert d2.attempts == 2
    assert len(received_bodies) == 2
    assert received_bodies[1]["data"] == original_payload
    assert "retry" not in received_bodies[1]["data"]
    assert received_idem_keys == ["idem-exact-1", "idem-exact-1"]

    # Force-retry on a future-scheduled failure MUST record an audit event
    d_force = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"ticket_id": "t-999"},
        idempotency_key="idem-force-1",
        http_client=httpx.Client(transport=httpx.MockTransport(fail_handler)),
        resolve_dns=False,
    )
    actor = db_session.get(User, str(owner["user"]["id"]))
    d_forced = svc.retry_delivery(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        delivery_id=d_force.id,
        actor=actor,
        force=True,
        http_client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
        resolve_dns=False,
    )
    assert d_forced.status == "delivered"
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    audit = (
        db_session.execute(
            select(AuditEvent).where(AuditEvent.action == "integration.delivery_force_retried")
        )
        .scalars()
        .all()
    )
    assert len(audit) == 1


@pytest.mark.integration
def test_worker_processes_due_recovers_expired_lease_and_marks_terminal_ssrf(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="p62-worker@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P62 Worker Org", slug="p62-worker-org")
    org_id = str(org["id"])
    secret = generate_webhook_secret()

    res = client.post(
        f"/api/v1/organizations/{org_id}/integrations",
        headers=auth_headers(tok),
        json={
            "provider_type": "webhook",
            "name": "Worker Hook",
            "endpoint_url": "https://93.184.216.34/hook",
            "signing_secret": secret,
            "subscribed_events": ["ticket.created"],
        },
    )
    wh_id = str(res.json()["id"])

    # Enqueue 3 deliveries: (1) due pending, (2) future retry, (3) expired processing lease
    now = datetime.now(UTC)
    d_due = WebhookDelivery(
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        idempotency_key="w-due-1",
        payload_json={"ticket_id": "due-1"},
        payload_version="v1",
        status="pending",
        attempts=0,
        max_attempts=3,
        next_retry_at=now - timedelta(seconds=5),
    )
    d_future = WebhookDelivery(
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        idempotency_key="w-future-1",
        payload_json={"ticket_id": "future-1"},
        payload_version="v1",
        status="failed",
        attempts=1,
        max_attempts=3,
        next_retry_at=now + timedelta(minutes=10),
    )
    d_lease = WebhookDelivery(
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        idempotency_key="w-lease-1",
        payload_json={"ticket_id": "lease-1"},
        payload_version="v1",
        status="processing",
        attempts=1,
        max_attempts=3,
        lease_owner="crashed-worker",
        lease_expires_at=now - timedelta(seconds=30),
    )
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    db_session.add_all([d_due, d_future, d_lease])
    db_session.commit()

    delivered_ids: list[str] = []

    def ok_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        delivered_ids.append(body["data"]["ticket_id"])
        return httpx.Response(200, text="ok")

    sf = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    worker = WebhookDeliveryWorker(
        session_factory=sf,
        http_client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
        resolve_dns=False,
    )
    processed = worker.run_once(organization_id=org_id, now=now)
    assert processed == 2
    assert set(delivered_ids) == {"due-1", "lease-1"}

    db_session.expire_all()
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    assert db_session.get(WebhookDelivery, d_due.id).status == "delivered"
    assert db_session.get(WebhookDelivery, d_lease.id).status == "delivered"
    assert db_session.get(WebhookDelivery, d_future.id).status == "failed"
    assert worker.metrics.recovered_leases == 1
    assert worker.metrics.succeeded == 2

    # Permanent SSRF failure MUST set terminal_failure=True immediately (no infinite retry)
    inst = db_session.get(IntegrationInstance, wh_id)
    assert inst is not None
    inst.endpoint_url = "https://100.64.0.10/blocked"
    db_session.commit()
    d_ssrf = IntegrationService().dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"ticket_id": "ssrf-1"},
        idempotency_key="w-ssrf-1",
        resolve_dns=False,
    )
    assert d_ssrf.status == "failed"
    assert d_ssrf.terminal_failure is True
    assert d_ssrf.next_retry_at is None

    # Tenant-safe metrics endpoint
    m_res = client.get(
        f"/api/v1/organizations/{org_id}/integrations/deliveries/metrics",
        headers=auth_headers(tok),
    )
    assert m_res.status_code == 200
    assert m_res.json()["delivered"] == 2
    assert m_res.json()["terminal_failures"] == 1


@pytest.mark.integration
def test_transactional_ticket_outbox_and_internal_note_isolation(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="p62-ticket@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P62 Ticket Org", slug="p62-ticket-org")
    org_id = str(org["id"])
    actor = db_session.get(User, str(owner["user"]["id"]))
    assert actor is not None

    # Create active integration subscribed to ticket lifecycle events
    res = client.post(
        f"/api/v1/organizations/{org_id}/integrations",
        headers=auth_headers(tok),
        json={
            "provider_type": "reference_echo",
            "name": "Ticket Outbox Hook",
            "subscribed_events": [
                "ticket.created",
                "ticket.assigned",
                "ticket.status_changed",
                "ticket.priority_changed",
                "ticket.operator_reply_added",
                "ticket.resolved",
                "ticket.internal_note_added",  # MUST still be blocked from external outbox
            ],
        },
    )
    assert res.status_code == 201
    inst_id = str(res.json()["id"])

    ts = TicketService()
    ticket = ts.create_ticket(
        db_session,
        organization_id=org_id,
        actor=actor,
        customer_user_id=actor.id,
        subject="Outbox Test",
        description="Hello",
    )
    ts.assign_ticket(
        db_session,
        organization_id=org_id,
        ticket_id=ticket.id,
        actor=actor,
        assignee_user_id=actor.id,
    )
    ts.update_priority(
        db_session,
        organization_id=org_id,
        ticket_id=ticket.id,
        actor=actor,
        priority=TicketPriority.HIGH,
    )
    ts.transition_status(
        db_session,
        organization_id=org_id,
        ticket_id=ticket.id,
        actor=actor,
        target_status=TicketStatus.RESOLVED,
    )
    ts.add_message(
        db_session,
        organization_id=org_id,
        ticket_id=ticket.id,
        actor=actor,
        content="SECRET_INTERNAL_NOTE_MUST_NEVER_LEAK",
        message_type=TicketMessageType.INTERNAL_NOTE,
    )
    ts.add_message(
        db_session,
        organization_id=org_id,
        ticket_id=ticket.id,
        actor=actor,
        content="Public operator reply",
        message_type=TicketMessageType.OPERATOR_REPLY,
    )

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    deliveries = (
        db_session.execute(
            select(WebhookDelivery).where(
                WebhookDelivery.organization_id == org_id,
                WebhookDelivery.integration_id == inst_id,
            )
        )
        .scalars()
        .all()
    )
    events = {d.event_type for d in deliveries}
    assert {
        "ticket.created",
        "ticket.assigned",
        "ticket.priority_changed",
        "ticket.status_changed",
        "ticket.resolved",
        "ticket.operator_reply_added",
    }.issubset(events)
    assert "ticket.internal_note_added" not in events

    serialized = json.dumps([d.payload_json for d in deliveries])
    assert "SECRET_INTERNAL_NOTE_MUST_NEVER_LEAK" not in serialized

    # Duplicate enqueue with same idempotency key is a no-op
    dup = enqueue_org_event(
        db_session,
        organization_id=org_id,
        event_type="ticket.created",
        payload={"ticket_id": ticket.id},
        idempotency_key=f"ticket.created:{ticket.id}:v1",
    )
    assert dup == []
