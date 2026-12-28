"""Unit, integration & security tests for business integrations, webhooks & SSRF defenses."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from app.core.errors import ValidationAppError
from app.modules.integrations.security import (
    compute_webhook_signature,
    validate_outbound_webhook_url,
    verify_webhook_signature,
)
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.unit
def test_webhook_hmac_signature_and_ssrf_validation() -> None:
    body = b'{"event_type":"ticket.created"}'
    ts = str(int(time.time()))
    sig = compute_webhook_signature(secret="super-secret-key", timestamp=ts, body=body)
    assert verify_webhook_signature(
        secret="super-secret-key", timestamp=ts, body=body, provided_signature=sig
    )
    assert not verify_webhook_signature(
        secret="wrong-secret", timestamp=ts, body=body, provided_signature=sig
    )
    assert not verify_webhook_signature(
        secret="super-secret-key",
        timestamp=str(int(time.time()) - 999),
        body=body,
        provided_signature=sig,
    )

    for bad_url in (
        "http://127.0.0.1:8080/hook",
        "http://localhost/hook",
        "http://10.0.0.1/hook",
        "http://169.254.169.254/latest/meta-data",
        "ftp://example.com/hook",
        "https://user:pass@example.com/hook",
    ):
        with pytest.raises(ValidationAppError):
            validate_outbound_webhook_url(bad_url, resolve_dns=False)


@pytest.mark.integration
def test_integration_lifecycle_secret_masking_and_inbound_replay_protection(
    client: TestClient,
) -> None:
    owner_a = register_and_login(client, email="int-oa@example.com")
    tok_a = str(owner_a["access_token"])
    org_a = create_org(client, token=tok_a, name="Int Org A", slug="int-org-a")
    org_a_id = str(org_a["id"])

    owner_b = register_and_login(client, email="int-ob@example.com")
    tok_b = str(owner_b["access_token"])
    org_b = create_org(client, token=tok_b, name="Int Org B", slug="int-org-b")
    org_b_id = str(org_b["id"])

    # Create reference echo adapter with write-only secret (>= 32 chars)
    secret = "my-strong-webhook-signing-secret-0123456789-1234"
    created = client.post(
        f"/api/v1/organizations/{org_a_id}/integrations",
        headers=auth_headers(tok_a),
        json={
            "provider_type": "reference_echo",
            "name": "Reference Echo",
            "signing_secret": secret,
            "subscribed_events": ["ticket.created"],
        },
    )
    assert created.status_code == 201, created.text
    inst = created.json()
    inst_id = str(inst["id"])
    # Raw secret MUST NEVER be returned
    assert secret not in json.dumps(inst)
    assert inst["secret_hint"] == "****1234"

    # Cross-tenant cannot read or delete
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/integrations/{inst_id}",
            headers=auth_headers(tok_b),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/integrations/{inst_id}",
            headers=auth_headers(tok_b),
        ).status_code
        == 404
    )

    # Dispatch idempotent test event
    d1 = client.post(
        f"/api/v1/organizations/{org_a_id}/integrations/{inst_id}/test-event",
        headers=auth_headers(tok_a),
        json={"event_type": "ticket.created", "idempotency_key": "idem-1"},
    )
    assert d1.status_code == 200
    assert d1.json()["status"] == "delivered"

    # SSRF URL rejected on webhook creation
    ssrf = client.post(
        f"/api/v1/organizations/{org_a_id}/integrations",
        headers=auth_headers(tok_a),
        json={
            "provider_type": "webhook",
            "name": "Bad SSRF",
            "endpoint_url": "http://127.0.0.1:9999/hook",
        },
    )
    assert ssrf.status_code == 400

    # Inbound HMAC-signed webhook succeeds once, replay rejected with 409
    raw_body = json.dumps({"event_type": "external.order.updated"}).encode("utf-8")
    ts = str(int(time.time()))
    sig = compute_webhook_signature(secret=secret, timestamp=ts, body=raw_body)
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Secret": secret,
        "X-Webhook-Timestamp": ts,
        "X-Signature-256": sig,
        "X-Webhook-Nonce": "nonce-abc-1",
    }
    in1 = client.post(
        f"/api/v1/organizations/{org_a_id}/integrations/{inst_id}/inbound",
        content=raw_body,
        headers=headers,
    )
    assert in1.status_code == 200, in1.text
    assert in1.json()["accepted"] is True

    in_replay = client.post(
        f"/api/v1/organizations/{org_a_id}/integrations/{inst_id}/inbound",
        content=raw_body,
        headers=headers,
    )
    assert in_replay.status_code == 409
    assert in_replay.json()["error"]["code"] == "webhook_replay_detected"

    # Bad signature rejected with 401
    bad_headers = {**headers, "X-Signature-256": "sha256=deadbeef", "X-Webhook-Nonce": "nonce-2"}
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/integrations/{inst_id}/inbound",
            content=raw_body,
            headers=bad_headers,
        ).status_code
        == 401
    )
