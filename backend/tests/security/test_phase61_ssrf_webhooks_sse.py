"""Phase 6.1 tests: pinned-IP SSRF, encrypted secrets, inbound limits, retries & live SSE."""

import json
import socket
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ValidationAppError
from app.core.tenant import apply_db_tenant_context
from app.modules.events.bus import InMemoryEventBus
from app.modules.integrations.models import WebhookReplayNonce
from app.modules.integrations.security import (
    PinnedIPNetworkBackend,
    compute_webhook_signature,
    decrypt_secret,
    encrypt_secret,
    generate_webhook_secret,
    resolve_and_validate_outbound_webhook_url,
)
from app.modules.integrations.service import IntegrationService
from tests.conftest import auth_headers, create_org, register_and_login


class _RecordingNetworkBackend:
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
        raise RuntimeError("stop_after_recording_peer_ip")

    def connect_unix_socket(self, path: str, timeout: float | None = None, socket_options=None):
        raise RuntimeError("unix_blocked")

    def sleep(self, seconds: float) -> None:
        pass


@pytest.mark.unit
def test_pinned_ip_ssrf_blocks_rebinding_mixed_dns_and_ipv4_mapped_ipv6() -> None:
    # 1. Mixed public + private DNS records MUST be rejected
    mixed_answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443)),
    ]
    with (
        patch("socket.getaddrinfo", return_value=mixed_answers),
        pytest.raises(ValidationAppError),
    ):
        resolve_and_validate_outbound_webhook_url("https://rebind.example.com/hook")

    # 2. IPv4-mapped IPv6 loopback MUST be rejected
    with pytest.raises(ValidationAppError):
        resolve_and_validate_outbound_webhook_url("https://[::ffff:127.0.0.1]/hook")

    # 3. Trailing-dot public hostname resolves once and PinnedIPNetworkBackend connects to exact IP
    public_answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
    ]
    with patch("socket.getaddrinfo", return_value=public_answers):
        target = resolve_and_validate_outbound_webhook_url("https://hooks.example.com./wh")
    assert target.validated_ips == ("93.184.216.34",)

    # Even if DNS were to rebind later, connect_tcp MUST use the pre-validated IP literal
    inner = _RecordingNetworkBackend()
    pinned = PinnedIPNetworkBackend(target, inner=inner)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="stop_after_recording_peer_ip"):
        pinned.connect_tcp("hooks.example.com", 443)
    assert inner.calls == [("93.184.216.34", 443)]
    assert pinned.connected_ips == ["93.184.216.34"]


@pytest.mark.unit
def test_encrypted_secret_envelope_roundtrip_and_tamper_detection() -> None:
    master = "platform-master-key-for-test-1234567890"
    secret = generate_webhook_secret()
    assert len(secret) >= 32
    envelope = encrypt_secret(secret, master_key=master)
    assert secret not in envelope
    assert decrypt_secret(envelope, master_key=master) == secret
    with pytest.raises(ValidationAppError):
        decrypt_secret(envelope[:-2] + "AA", master_key=master)


@pytest.mark.integration
def test_inbound_size_limit_disabled_integration_rotation_and_retry(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="p61-owner@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P61 Org", slug="p61-org")
    org_id = str(org["id"])

    # Weak secret (< 32 chars) rejected with 422
    weak = client.post(
        f"/api/v1/organizations/{org_id}/integrations",
        headers=auth_headers(tok),
        json={"provider_type": "reference_echo", "name": "Weak", "signing_secret": "short1234"},
    )
    assert weak.status_code == 422

    # Strong secret accepted & rotated
    secret = generate_webhook_secret()
    created = client.post(
        f"/api/v1/organizations/{org_id}/integrations",
        headers=auth_headers(tok),
        json={
            "provider_type": "reference_echo",
            "name": "Echo Hardened",
            "signing_secret": secret,
        },
    )
    assert created.status_code == 201
    inst_id = str(created.json()["id"])

    rotated = client.post(
        f"/api/v1/organizations/{org_id}/integrations/{inst_id}/rotate-secret",
        headers=auth_headers(tok),
        json={},
    )
    assert rotated.status_code == 200
    active_secret = str(rotated.json()["signing_secret"])
    assert active_secret != secret
    assert len(active_secret) >= 32

    # Oversized inbound webhook body rejected with 413
    oversized = b'{"event_type":"x","pad":"' + (b"a" * 300000) + b'"}'
    ts = str(int(time.time()))
    sig = compute_webhook_signature(secret=active_secret, timestamp=ts, body=oversized)
    r_big = client.post(
        f"/api/v1/organizations/{org_id}/integrations/{inst_id}/inbound",
        content=oversized,
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Secret": active_secret,
            "X-Webhook-Timestamp": ts,
            "X-Signature-256": sig,
            "X-Webhook-Nonce": "nonce-big",
        },
    )
    assert r_big.status_code == 413

    # Malformed JSON leaves ZERO nonce rows
    bad_json = b"{not-json"
    bad_sig = compute_webhook_signature(secret=active_secret, timestamp=ts, body=bad_json)
    r_bad = client.post(
        f"/api/v1/organizations/{org_id}/integrations/{inst_id}/inbound",
        content=bad_json,
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Secret": active_secret,
            "X-Webhook-Timestamp": ts,
            "X-Signature-256": bad_sig,
            "X-Webhook-Nonce": "nonce-bad-json",
        },
    )
    assert r_bad.status_code == 400
    nonces = (
        db_session.execute(
            select(WebhookReplayNonce).where(WebhookReplayNonce.nonce == "nonce-bad-json")
        )
        .scalars()
        .all()
    )
    assert nonces == []

    # Disable integration -> inbound rejected with 409 integration_disabled
    client.patch(
        f"/api/v1/organizations/{org_id}/integrations/{inst_id}",
        headers=auth_headers(tok),
        json={"status": "disabled"},
    )
    ok_body = json.dumps({"event_type": "order.updated"}).encode("utf-8")
    ok_sig = compute_webhook_signature(secret=active_secret, timestamp=ts, body=ok_body)
    r_dis = client.post(
        f"/api/v1/organizations/{org_id}/integrations/{inst_id}/inbound",
        content=ok_body,
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Secret": active_secret,
            "X-Webhook-Timestamp": ts,
            "X-Signature-256": ok_sig,
            "X-Webhook-Nonce": "nonce-disabled",
        },
    )
    assert r_dis.status_code == 409
    assert r_dis.json()["error"]["code"] == "integration_disabled"

    # Durable outbound webhook retry lifecycle with mocked transport
    wh = client.post(
        f"/api/v1/organizations/{org_id}/integrations",
        headers=auth_headers(tok),
        json={
            "provider_type": "webhook",
            "name": "Retry Hook",
            "endpoint_url": "https://93.184.216.34/hook",
            "signing_secret": active_secret,
        },
    )
    assert wh.status_code == 201
    wh_id = str(wh.json()["id"])

    svc = IntegrationService()
    fail_client = httpx.Client(
        transport=httpx.MockTransport(lambda _req: httpx.Response(500, text="err"))
    )
    delivery = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"ticket_id": "t1"},
        idempotency_key="retry-key-1",
        http_client=fail_client,
        resolve_dns=False,
    )
    assert delivery.status == "failed"
    assert delivery.attempts == 1
    assert delivery.next_retry_at is not None

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    delivery.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()

    ok_client = httpx.Client(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="ok"))
    )
    retried = svc.retry_delivery(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        delivery_id=delivery.id,
        http_client=ok_client,
        resolve_dns=False,
    )
    assert retried.status == "delivered"
    assert retried.attempts == 2
    assert retried.delivered_at is not None

    # Already-delivered record cannot be retried again
    with pytest.raises(ConflictError):
        svc.retry_delivery(
            db_session,
            organization_id=org_id,
            integration_id=wh_id,
            delivery_id=delivery.id,
            http_client=ok_client,
            resolve_dns=False,
        )


@pytest.mark.unit
def test_event_bus_live_subscribe_replay_internal_filter_and_backpressure() -> None:
    bus = InMemoryEventBus(max_events_per_org=20)
    e1 = bus.publish(organization_id="org-a", event_type="ticket.created", payload={"n": 1})
    bus.publish(
        organization_id="org-a",
        event_type="ticket.internal_note_added",
        payload={"secret": "private"},
        is_internal_only=True,
    )
    bus.publish(organization_id="org-b", event_type="ticket.created", payload={"n": 99})

    sub_cust = bus.subscribe(
        organization_id="org-a", after_seq=e1.seq, include_internal=False, max_queue_size=2
    )
    sub_op = bus.subscribe(
        organization_id="org-a", after_seq=0, include_internal=True, max_queue_size=2
    )
    assert bus.subscriber_count("org-a") == 2

    # Customer MUST NOT receive internal note or Org B event
    assert sub_cust.get(timeout=0.05) is None
    # Operator receives both Org A events
    assert sub_op.get(timeout=0.05) is not None
    assert sub_op.get(timeout=0.05) is not None

    # Slow consumer backpressure drops oldest without blocking
    for i in range(5):
        bus.publish(organization_id="org-a", event_type="ticket.updated", payload={"i": i})
    assert sub_cust.dropped_count >= 3

    # Disconnect cleanup removes subscribers cleanly
    sub_cust.close()
    sub_op.close()
    assert bus.subscriber_count("org-a") == 0
