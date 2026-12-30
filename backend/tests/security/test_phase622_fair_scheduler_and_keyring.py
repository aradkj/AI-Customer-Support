"""Phase 6.2.2 tests: fair >100-tenant round-robin scheduling, function owner & full key ring."""

import concurrent.futures
import json
import os
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.tenant import apply_db_tenant_context
from app.core.types import DataTransferPolicy
from app.modules.integrations.models import IntegrationInstance, WebhookDelivery
from app.modules.integrations.security import (
    decrypt_secret,
    encrypt_secret,
    generate_webhook_secret,
    parse_previous_keys,
)
from app.modules.integrations.worker import WebhookDeliveryWorker, verify_worker_db_role
from app.modules.organizations.models import Organization


@pytest.mark.unit
def test_keyring_production_validation_enforces_strength_on_all_previous_keys() -> None:
    strong_app = "S7x!qP9vL2mK5nR8wT1yZ4cB6hJ0dF3g"
    strong_k2 = "K9!mX2vP5qL8nR1wT4yZ7cB0hJ3dF6gA"
    strong_k1 = "P3$vN6bM9xC2zL5kJ8hG1fD4sA7qW0eR"

    # Weak/short previous key rejected without leaking secret value
    short_prev = "too-short-prev"
    with pytest.raises(ValueError) as exc_short:
        Settings(
            app_env="production",
            secret_key=strong_app,
            webhook_encryption_key=strong_k2,
            webhook_encryption_key_id="k2",
            webhook_encryption_previous_keys=f"k1:{short_prev}",
        ).validate_production_safety()
    assert "k1" in str(exc_short.value)
    assert short_prev not in str(exc_short.value)

    # Low-entropy repeated-character previous key rejected
    repeat_prev = "Z" * 40
    with pytest.raises(ValueError, match="entropy") as exc_ent:
        Settings(
            app_env="production",
            secret_key=strong_app,
            webhook_encryption_key=strong_k2,
            webhook_encryption_key_id="k2",
            webhook_encryption_previous_keys=f"k1:{repeat_prev}",
        ).validate_production_safety()
    assert repeat_prev not in str(exc_ent.value)

    # Known development placeholder in previous key rejected
    placeholder_prev = "dev-only-webhook-encryption-key-change-me"
    with pytest.raises(ValueError, match="development/placeholder") as exc_ph:
        Settings(
            app_env="production",
            secret_key=strong_app,
            webhook_encryption_key=strong_k2,
            webhook_encryption_key_id="k2",
            webhook_encryption_previous_keys=f"k1:{placeholder_prev}",
        ).validate_production_safety()
    assert placeholder_prev not in str(exc_ph.value)

    # Duplicate previous key IDs rejected
    with pytest.raises(ValueError, match="Duplicate key_id"):
        Settings(
            app_env="production",
            secret_key=strong_app,
            webhook_encryption_key=strong_k2,
            webhook_encryption_key_id="k2",
            webhook_encryption_previous_keys=f"k1:{strong_k1},k1:{strong_k1}",
        ).validate_production_safety()

    # Valid multi-key rotation passes and decrypts existing v2 envelope with previous key
    cfg = Settings(
        app_env="production",
        secret_key=strong_app,
        database_url="postgresql+psycopg://app_runtime:secret@db.internal:5432/support",
        webhook_encryption_key=strong_k2,
        webhook_encryption_key_id="k2",
        webhook_encryption_previous_keys=f"k1:{strong_k1}",
    )
    cfg.validate_production_safety()
    raw_secret = generate_webhook_secret()
    env_k1 = encrypt_secret(raw_secret, master_key=strong_k1, key_id="k1", organization_id="org-x")
    prev_map = parse_previous_keys(cfg.webhook_encryption_previous_keys)
    assert (
        decrypt_secret(
            env_k1,
            master_key=strong_k2,
            key_id="k2",
            previous_keys=prev_map,
            organization_id="org-x",
        )
        == raw_secret
    )


@pytest.mark.integration
def test_fair_round_robin_scheduler_prevents_starvation_over_100_orgs(
    db_session: Session,
) -> None:
    """Create 115 orgs; keep first 100 busy; prove orgs 101..115 are processed fairly."""
    now = datetime.now(UTC)
    total_orgs = 115
    org_ids = [f"org-{i:04d}" for i in range(1, total_orgs + 1)]
    tail_orgs = set(org_ids[100:])

    # Seed 115 orgs + active reference_echo integrations + pending deliveries
    for idx, oid in enumerate(org_ids, start=1):
        apply_db_tenant_context(db_session, org_id=oid, bypass_rls=True)
        org = Organization(
            id=oid,
            name=f"Fair Org {idx}",
            slug=f"fair-org-{idx}",
            status="active",
            data_transfer_policy=DataTransferPolicy.LOCAL_ONLY.value,
            settings_json={},
        )
        db_session.add(org)
        db_session.flush()
        inst = IntegrationInstance(
            id=f"inst-{idx:04d}",
            organization_id=oid,
            provider_type="webhook",
            name=f"Hook {idx}",
            status="active",
            endpoint_url="https://93.184.216.34/hook",
            subscribed_events_json=["ticket.created"],
            config_json={},
        )
        db_session.add(inst)
        db_session.flush()
        db_session.add(
            WebhookDelivery(
                id=f"del-{idx:04d}-1",
                organization_id=oid,
                integration_id=inst.id,
                event_type="ticket.created",
                idempotency_key=f"fair-k-{idx}-1",
                payload_json={"org": oid},
                payload_version="v1",
                status="pending",
                attempts=0,
                max_attempts=3,
                next_retry_at=now - timedelta(seconds=1),
            )
        )
    db_session.commit()

    delivered_orgs: list[str] = []
    lock = threading.Lock()

    def ok_handler(req: httpx.Request) -> httpx.Response:
        oid = json.loads(req.content.decode("utf-8"))["data"]["org"]
        with lock:
            delivered_orgs.append(oid)
        return httpx.Response(200, text="ok")

    worker_url = os.environ.get("WEBHOOK_WORKER_DATABASE_URL", "")
    is_pg = worker_url.startswith("postgresql")
    if is_pg:
        worker_engine = create_engine(worker_url, pool_pre_ping=True)
        worker_sf = sessionmaker(bind=worker_engine, expire_on_commit=False)
        with worker_sf() as ws:
            info = verify_worker_db_role(ws)
            assert info["rolsuper"] is False
            assert info["rolbypassrls"] is False

            # Worker MUST NOT be able to escalate to discovery function owner
            with pytest.raises(ProgrammingError):
                ws.execute(text("SET ROLE webhook_discovery_owner"))
            ws.rollback()

            # Worker MUST NOT read control-plane cursor table directly
            with pytest.raises(ProgrammingError):
                ws.execute(text("SELECT * FROM public.webhook_scheduler_state"))
            ws.rollback()

            # NULL/negative/huge p_limit must remain strictly bounded (never fail/unbounded)
            lim_null = ws.execute(
                text(
                    "SELECT organization_id FROM public.webhook_worker_discover_due_orgs(:n, NULL)"
                ),
                {"n": now},
            ).all()
            assert len(lim_null) <= 100
            ws.rollback()
    else:
        worker_sf = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    client = httpx.Client(transport=httpx.MockTransport(ok_handler))

    # Cycle 1: processes first page (100 orgs) and advances durable cursor in DB
    w1 = WebhookDeliveryWorker(session_factory=worker_sf, http_client=client, resolve_dns=False)
    p1 = w1.run_once(now=now, enforce_role=True)
    assert p1 == 100

    # Keep first 100 orgs CONTINUOUSLY busy by inserting fresh due deliveries!
    for idx, oid in enumerate(org_ids[:100], start=1):
        apply_db_tenant_context(db_session, org_id=oid, bypass_rls=True)
        db_session.add(
            WebhookDelivery(
                id=f"del-{idx:04d}-busy",
                organization_id=oid,
                integration_id=f"inst-{idx:04d}",
                event_type="ticket.created",
                idempotency_key=f"fair-busy-{idx}",
                payload_json={"org": oid},
                payload_version="v1",
                status="pending",
                attempts=0,
                max_attempts=3,
                next_retry_at=now - timedelta(seconds=1),
            )
        )
    db_session.commit()

    # Cycle 2: BRAND-NEW worker instance (simulates restart!).
    # MUST discover and deliver ALL 15 tail orgs (101..115) despite first 100 being busy!
    w2 = WebhookDeliveryWorker(session_factory=worker_sf, http_client=client, resolve_dns=False)
    p2 = w2.run_once(now=now, enforce_role=True)
    assert p2 == 100
    assert tail_orgs.issubset(set(delivered_orgs))


@pytest.mark.integration
def test_concurrent_workers_do_not_double_deliver_same_record(db_session: Session) -> None:
    """Two concurrent workers polling simultaneously must claim each delivery exactly once."""
    now = datetime.now(UTC)
    oid = "org-conc-1"
    apply_db_tenant_context(db_session, org_id=oid, bypass_rls=True)
    db_session.add(
        Organization(
            id=oid,
            name="Concurrent Org",
            slug="concurrent-org",
            status="active",
            data_transfer_policy=DataTransferPolicy.LOCAL_ONLY.value,
            settings_json={},
        )
    )
    db_session.flush()
    db_session.add(
        IntegrationInstance(
            id="inst-conc-1",
            organization_id=oid,
            provider_type="webhook",
            name="Conc Hook",
            status="active",
            endpoint_url="https://93.184.216.34/hook",
            subscribed_events_json=["ticket.created"],
            config_json={},
        )
    )
    db_session.flush()
    for i in range(10):
        db_session.add(
            WebhookDelivery(
                id=f"del-conc-{i}",
                organization_id=oid,
                integration_id="inst-conc-1",
                event_type="ticket.created",
                idempotency_key=f"conc-k-{i}",
                payload_json={"idx": i},
                payload_version="v1",
                status="pending",
                attempts=0,
                max_attempts=3,
                next_retry_at=now - timedelta(seconds=1),
            )
        )
    db_session.commit()

    seen: list[int] = []
    lock = threading.Lock()

    def ok_handler(req: httpx.Request) -> httpx.Response:
        idx = json.loads(req.content.decode("utf-8"))["data"]["idx"]
        with lock:
            seen.append(idx)
        return httpx.Response(200, text="ok")

    worker_url = os.environ.get("WEBHOOK_WORKER_DATABASE_URL", "")
    if worker_url.startswith("postgresql"):
        sf = sessionmaker(
            bind=create_engine(worker_url, pool_pre_ping=True), expire_on_commit=False
        )
    else:
        sf = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    barrier = threading.Barrier(2)

    def run_worker() -> int:
        c = httpx.Client(transport=httpx.MockTransport(ok_handler))
        w = WebhookDeliveryWorker(session_factory=sf, http_client=c, resolve_dns=False)
        barrier.wait()
        return w.run_once(now=now)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run_worker(), range(2)))

    assert sum(results) == 10
    assert sorted(seen) == list(range(10))


@pytest.mark.integration
def test_concurrent_scheduler_init_empty_table_no_integrity_error(db_session: Session) -> None:
    """Reproduce CI run 52331670475: two workers initializing empty webhook_scheduler_state."""
    if db_session.bind is not None and db_session.bind.dialect.name == "postgresql":
        # PostgreSQL initializes the row in migration 0012 and enforces ownership.
        return

    sf = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    now = datetime.now(UTC)
    for _iteration in range(20):
        with sf() as setup:
            setup.execute(text("DELETE FROM webhook_scheduler_state"))
            setup.commit()

        barrier = threading.Barrier(2)

        def run_init(b: threading.Barrier = barrier) -> int:
            w = WebhookDeliveryWorker(session_factory=sf, resolve_dns=False)
            b.wait()
            return w.run_once(now=now)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            res = list(pool.map(lambda _: run_init(), range(2)))

        assert res == [0, 0]
        with sf() as check:
            rows = check.execute(text("SELECT id FROM webhook_scheduler_state")).all()
            assert rows == [("default",)]


@pytest.mark.integration
def test_pg_provisioning_catalog_invariants_under_worker_connection() -> None:
    """Verify actual catalog ACLs, ownership, membership & FORCE RLS from the real SQL script."""
    worker_url = os.environ.get("WEBHOOK_WORKER_DATABASE_URL", "")
    if not worker_url.startswith("postgresql"):
        pytest.skip("PostgreSQL-only catalog verification test")

    worker_engine = create_engine(worker_url, pool_pre_ping=True)
    with worker_engine.connect() as conn:
        # 1. Exact attributes for webhook_worker
        row = conn.execute(
            text(
                "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole "
                "FROM pg_roles WHERE rolname = 'webhook_worker'"
            )
        ).one()
        assert row == (True, False, False, False, False)

        # 2. Function owner is webhook_discovery_owner, SECURITY DEFINER, plpgsql, exact search_path
        fn_owner, prosecdef, lanname, proconfig, has_exec, public_exec = conn.execute(
            text(
                "SELECT pg_get_userbyid(p.proowner), p.prosecdef, l.lanname, p.proconfig, "
                "       has_function_privilege('webhook_worker', p.oid, 'EXECUTE'), "
                "       EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl, ARRAY[]::aclitem[])) a "
                "               WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE') "
                "FROM pg_proc p "
                "JOIN pg_language l ON l.oid = p.prolang "
                "WHERE p.oid = 'public.webhook_worker_discover_due_orgs(timestamptz,integer)'"
                "::regprocedure"
            )
        ).one()
        assert fn_owner == "webhook_discovery_owner"
        assert prosecdef is True
        assert lanname == "plpgsql"
        assert proconfig == ["search_path=public, pg_temp"]
        assert has_exec is True
        assert public_exec is False

        # 2b. Exact minimal privilege surface of webhook_discovery_owner
        assert (
            conn.execute(
                text(
                    "SELECT has_column_privilege("
                    "'webhook_discovery_owner', 'public.webhook_deliveries', "
                    "'payload_json', 'SELECT')"
                )
            ).scalar_one()
            is False
        )
        for denied_tbl in (
            "public.integration_instances",
            "public.tickets",
            "public.audit_events",
            "public.users",
        ):
            assert (
                conn.execute(
                    text("SELECT has_table_privilege('webhook_discovery_owner', :t, 'SELECT')"),
                    {"t": denied_tbl},
                ).scalar_one()
                is False
            )

        # 3. Neither worker nor discovery owner retains CREATE on public
        assert (
            conn.execute(
                text("SELECT has_schema_privilege('webhook_worker', 'public', 'CREATE')")
            ).scalar_one()
            is False
        )
        assert (
            conn.execute(
                text("SELECT has_schema_privilege('webhook_discovery_owner', 'public', 'CREATE')")
            ).scalar_one()
            is False
        )

        # 4. Worker cannot SET ROLE to owner or access webhook_scheduler_state
        with pytest.raises(ProgrammingError):
            conn.execute(text("SET ROLE webhook_discovery_owner"))
        conn.rollback()
        with pytest.raises(ProgrammingError):
            conn.execute(text("SELECT * FROM public.webhook_scheduler_state"))
        conn.rollback()

        # 5. FORCE RLS verified on core tenant-owned tables
        for tbl in ("public.webhook_deliveries", "public.integration_instances", "public.tickets"):
            rls, force_rls = conn.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE oid = to_regclass(:t)"
                ),
                {"t": tbl},
            ).one()
            assert rls is True and force_rls is True
