"""Phase 6.2.1 tests: legacy v1 secret migration, prod key enforcement & least-privilege worker."""

import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.errors import ValidationAppError
from app.core.tenant import apply_db_tenant_context
from app.modules.audit.models import AuditEvent
from app.modules.integrations.models import IntegrationInstance, WebhookDelivery
from app.modules.integrations.security import (
    compute_webhook_signature,
    decrypt_legacy_v1_secret,
    decrypt_secret,
    digest_secret,
    generate_webhook_secret,
    mask_secret_hint,
)
from app.modules.integrations.service import IntegrationService
from app.modules.integrations.worker import WebhookDeliveryWorker, verify_worker_db_role
from tests.conftest import auth_headers, create_org, register_and_login


def _historical_phase61_encrypt_v1(plaintext: str, *, master_key: str) -> str:
    """Exact copy of historical Phase 6.1 (commit c87a70f) encrypt_secret()."""
    raw = master_key.encode("utf-8")
    enc_key = hmac.new(raw, b"webhook-secret-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(raw, b"webhook-secret-mac-v1", hashlib.sha256).digest()
    nonce = secrets.token_bytes(16)
    pt = plaintext.encode("utf-8")
    ks = bytearray()
    counter = 0
    while len(ks) < len(pt):
        ks.extend(hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest())
        counter += 1
    ct = bytes(a ^ b for a, b in zip(pt, bytes(ks[: len(pt)]), strict=True))
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    return (
        f"v1:{base64.urlsafe_b64encode(nonce).decode()}"
        f":{base64.urlsafe_b64encode(ct).decode()}"
        f":{base64.urlsafe_b64encode(tag).decode()}"
    )


@pytest.mark.unit
def test_legacy_v1_decrypt_authenticates_and_rejects_tampering() -> None:
    master = "historical-phase61-master-key-32-bytes-ok"
    secret = generate_webhook_secret()
    env = _historical_phase61_encrypt_v1(secret, master_key=master)

    # Genuine v1 decrypts to exact original plaintext
    assert decrypt_legacy_v1_secret(env, master_key=master) == secret

    # Wrong key rejected
    with pytest.raises(ValidationAppError) as exc_key:
        decrypt_legacy_v1_secret(env, master_key="wrong-key-value-32-bytes-long-abc")
    assert exc_key.value.code == "secret_tampered"

    # Modified ciphertext rejected
    parts = env.split(":")
    ct_raw = bytearray(base64.urlsafe_b64decode(parts[2]))
    ct_raw[0] ^= 0xFF
    bad_ct = f"v1:{parts[1]}:{base64.urlsafe_b64encode(bytes(ct_raw)).decode()}:{parts[3]}"
    with pytest.raises(ValidationAppError):
        decrypt_legacy_v1_secret(bad_ct, master_key=master)

    # Modified tag rejected
    tag_raw = bytearray(base64.urlsafe_b64decode(parts[3]))
    tag_raw[-1] ^= 0x01
    bad_tag = f"v1:{parts[1]}:{parts[2]}:{base64.urlsafe_b64encode(bytes(tag_raw)).decode()}"
    with pytest.raises(ValidationAppError):
        decrypt_legacy_v1_secret(bad_tag, master_key=master)


@pytest.mark.unit
def test_production_encryption_key_policy_rejects_known_defaults_and_bad_keyrings() -> None:
    strong_secret = "S7x!qP9vL2mK5nR8wT1yZ4cB6hJ0dF3g"
    # Missing key
    with pytest.raises(ValueError, match="WEBHOOK_ENCRYPTION_KEY"):
        Settings(
            app_env="production", secret_key=strong_secret, webhook_encryption_key=""
        ).validate_production_safety()

    # Old Docker Compose hardcoded fallback MUST be rejected
    with pytest.raises(ValueError, match="development/placeholder"):
        Settings(
            app_env="production",
            secret_key=strong_secret,
            webhook_encryption_key="dev-only-webhook-encryption-key-change-me",
        ).validate_production_safety()

    # Short key rejected
    with pytest.raises(ValueError, match="32"):
        Settings(
            app_env="production",
            secret_key=strong_secret,
            webhook_encryption_key="short-key-123",
        ).validate_production_safety()

    # Low-entropy repeated key rejected
    with pytest.raises(ValueError, match="entropy"):
        Settings(
            app_env="production",
            secret_key=strong_secret,
            webhook_encryption_key="A" * 40,
        ).validate_production_safety()

    # Duplicate key_id in previous_keys rejected
    with pytest.raises(ValueError, match="Duplicate key_id"):
        Settings(
            app_env="production",
            secret_key=strong_secret,
            webhook_encryption_key="K9!mX2vP5qL8nR1wT4yZ7cB0hJ3dF6gA",
            webhook_encryption_key_id="k1",
            webhook_encryption_previous_keys="k1:OldKeyValueAtLeast32CharsLong12345",
        ).validate_production_safety()

    # Malformed previous_keys entry rejected
    with pytest.raises(ValueError, match="key_id:secret"):
        Settings(
            app_env="production",
            secret_key=strong_secret,
            webhook_encryption_key="K9!mX2vP5qL8nR1wT4yZ7cB0hJ3dF6gA",
            webhook_encryption_previous_keys="missing-colon",
        ).validate_production_safety()

    # Strong dedicated key passes cleanly
    Settings(
        app_env="production",
        secret_key=strong_secret,
        database_url="postgresql+psycopg://app_runtime:secret@db.internal:5432/support",
        webhook_encryption_key="K9!mX2vP5qL8nR1wT4yZ7cB0hJ3dF6gA",
        webhook_encryption_key_id="k2",
        webhook_encryption_previous_keys="k1:OldKeyValueAtLeast32CharsLong12345",
    ).validate_production_safety()


@pytest.mark.integration
def test_legacy_v1_secret_lazily_migrates_to_v2_and_signs_outbound(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="p621-legacy@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P621 Legacy Org", slug="p621-legacy-org")
    org_id = str(org["id"])

    settings = get_settings()
    master = settings.webhook_encryption_key or settings.secret_key
    raw_secret = generate_webhook_secret()
    legacy_env = _historical_phase61_encrypt_v1(raw_secret, master_key=master)
    orig_digest = digest_secret(raw_secret)
    orig_hint = mask_secret_hint(raw_secret)

    # Seed an integration with a genuine Phase 6.1 v1 envelope
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    inst = IntegrationInstance(
        organization_id=org_id,
        provider_type="webhook",
        name="Legacy V1 Hook",
        status="active",
        endpoint_url="https://93.184.216.34/hook",
        secret_hint=orig_hint,
        signing_secret_digest=orig_digest,
        signing_secret_encrypted=legacy_env,
        subscribed_events_json=["ticket.created"],
        config_json={},
    )
    db_session.add(inst)
    db_session.commit()

    seen_sig: dict[str, str | bytes] = {}

    def ok_handler(req: httpx.Request) -> httpx.Response:
        seen_sig["ts"] = req.headers["X-Webhook-Timestamp"]
        seen_sig["sig"] = req.headers["X-Signature-256"]
        seen_sig["body"] = req.content
        return httpx.Response(200, text="ok")

    d = IntegrationService().dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=inst.id,
        event_type="ticket.created",
        payload={"ticket_id": "leg-1"},
        idempotency_key="leg-idem-1",
        http_client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
        resolve_dns=False,
    )
    assert d.status == "delivered"

    # Signature MUST match the exact original secret
    expected_sig = compute_webhook_signature(
        secret=raw_secret,
        timestamp=str(seen_sig["ts"]),
        body=bytes(seen_sig["body"]),  # type: ignore[arg-type]
    )
    assert seen_sig["sig"] == expected_sig

    # Stored envelope MUST now be AES-256-GCM v2, preserving digest & hint
    db_session.expire_all()
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    migrated = db_session.get(IntegrationInstance, inst.id)
    assert migrated is not None
    assert migrated.signing_secret_encrypted is not None
    assert migrated.signing_secret_encrypted.startswith(f"v2:{settings.webhook_encryption_key_id}:")
    assert migrated.signing_secret_digest == orig_digest
    assert migrated.secret_hint == orig_hint
    assert (
        decrypt_secret(
            migrated.signing_secret_encrypted,
            master_key=master,
            key_id=settings.webhook_encryption_key_id,
            organization_id=org_id,
        )
        == raw_secret
    )

    # Audit event MUST NOT contain plaintext secret or ciphertext
    audits = (
        db_session.execute(
            select(AuditEvent).where(AuditEvent.action == "integration.secret_migrated_v1_to_v2")
        )
        .scalars()
        .all()
    )
    assert len(audits) == 1
    meta_dump = json.dumps(audits[0].metadata_json or {})
    assert raw_secret not in meta_dump
    assert legacy_env not in meta_dump


@pytest.mark.integration
def test_unscoped_worker_run_once_discovers_and_delivers_multiple_tenants(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="p621-multi@example.com")
    tok = str(owner["access_token"])
    org_a = create_org(client, token=tok, name="P621 Org A", slug="p621-org-a")
    org_b = create_org(client, token=tok, name="P621 Org B", slug="p621-org-b")
    org_a_id, org_b_id = str(org_a["id"]), str(org_b["id"])

    def mk_hook(oid: str, name: str) -> str:
        r = client.post(
            f"/api/v1/organizations/{oid}/integrations",
            headers=auth_headers(tok),
            json={
                "provider_type": "webhook",
                "name": name,
                "endpoint_url": "https://93.184.216.34/hook",
                "signing_secret": generate_webhook_secret(),
                "subscribed_events": ["ticket.created"],
            },
        )
        assert r.status_code == 201
        return str(r.json()["id"])

    wh_a = mk_hook(org_a_id, "Hook A")
    wh_b = mk_hook(org_b_id, "Hook B")
    now = datetime.now(UTC)

    apply_db_tenant_context(db_session, org_id=org_a_id, bypass_rls=False)
    d_a = WebhookDelivery(
        organization_id=org_a_id,
        integration_id=wh_a,
        event_type="ticket.created",
        idempotency_key="mt-a-1",
        payload_json={"tenant": "A"},
        payload_version="v1",
        status="pending",
        attempts=0,
        max_attempts=3,
        next_retry_at=now - timedelta(seconds=1),
    )
    db_session.add(d_a)
    db_session.commit()

    apply_db_tenant_context(db_session, org_id=org_b_id, bypass_rls=False)
    d_b = WebhookDelivery(
        organization_id=org_b_id,
        integration_id=wh_b,
        event_type="ticket.created",
        idempotency_key="mt-b-1",
        payload_json={"tenant": "B"},
        payload_version="v1",
        status="pending",
        attempts=0,
        max_attempts=3,
        next_retry_at=now - timedelta(seconds=1),
    )
    db_session.add(d_b)
    db_session.commit()

    seen: list[str] = []

    def ok_handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content.decode("utf-8"))["data"]["tenant"])
        return httpx.Response(200, text="ok")

    worker_url = os.environ.get("WEBHOOK_WORKER_DATABASE_URL", "")
    if worker_url.startswith("postgresql"):
        # REAL PostgreSQL least-privilege webhook_worker role verification!
        worker_engine = create_engine(worker_url, pool_pre_ping=True)
        worker_sf = sessionmaker(bind=worker_engine, expire_on_commit=False)
        with worker_sf() as ws:
            info = verify_worker_db_role(ws)
            assert info["rolsuper"] is False
            assert info["rolbypassrls"] is False
            # Cross-tenant isolation check: scoped to A MUST NOT see B
            apply_db_tenant_context(ws, org_id=org_a_id, bypass_rls=False)
            assert ws.get(WebhookDelivery, d_b.id) is None
            apply_db_tenant_context(ws, org_id=org_b_id, bypass_rls=False)
            assert ws.get(WebhookDelivery, d_a.id) is None
    else:
        worker_sf = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    worker = WebhookDeliveryWorker(
        session_factory=worker_sf,
        http_client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
        resolve_dns=False,
    )
    # CRITICAL: call run_once() WITHOUT manually supplying organization_id!
    processed = worker.run_once(now=now, enforce_role=True)
    assert processed == 2
    assert set(seen) == {"A", "B"}
    assert worker.metrics.orgs_discovered >= 2
    assert worker.metrics.succeeded == 2
