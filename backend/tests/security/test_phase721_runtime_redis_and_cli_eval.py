"""Phase 7.2.1 tests: Redis runtime wiring, per-org Lua sequencing, live eval CLI & backup."""

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.modules.agent.live_eval import main as live_eval_main
from app.modules.events.bus import InMemoryEventBus
from app.modules.events.redis_bus import RedisStreamsEventBus


@pytest.mark.unit
def test_event_bus_factory_wires_memory_and_fails_loudly_for_missing_redis(tmp_path: Path) -> None:
    db_file = tmp_path / "ev_mem.db"
    mem_settings = Settings(
        app_env="testing",
        database_url=f"sqlite:///{db_file}",
        event_bus_backend="memory",
    )
    app_mem = create_app(settings=mem_settings)
    assert isinstance(app_mem.state.event_bus, InMemoryEventBus)

    redis_settings = Settings(
        app_env="testing",
        database_url=f"sqlite:///{db_file}",
        event_bus_backend="redis",
        redis_url="",
    )
    with pytest.raises(ValueError, match="REDIS_URL"):
        create_app(settings=redis_settings)


@pytest.mark.integration
def test_real_redis_runtime_per_org_sequencing_no_false_retention_expiration(
    tmp_path: Path,
) -> None:
    redis_url = os.environ.get("EVENT_BUS_TEST_REDIS_URL", "")
    if not redis_url:
        pytest.skip("EVENT_BUS_TEST_REDIS_URL not configured (runs in CI with redis:7-alpine)")

    prefix = f"ci:p721:{os.getpid()}"
    db_file = tmp_path / "ev_redis.db"
    settings = Settings(
        app_env="testing",
        database_url=f"sqlite:///{db_file}",
        event_bus_backend="redis",
        redis_url=redis_url,
        event_bus_stream_prefix=prefix,
        event_bus_stream_maxlen=50,
    )
    app_a = create_app(settings=settings)
    app_b = create_app(settings=settings)
    assert isinstance(app_a.state.event_bus, RedisStreamsEventBus)
    assert isinstance(app_b.state.event_bus, RedisStreamsEventBus)

    with TestClient(app_a) as client_a, TestClient(app_b) as _client_b:
        r_ready = client_a.get("/api/v1/ready")
        assert r_ready.status_code == 200
        assert r_ready.json()["dependencies"]["event_bus"] == {
            "status": "ok",
            "detail": "redis",
        }
        r_metrics = client_a.get("/api/v1/metrics")
        assert r_metrics.status_code == 200
        assert r_metrics.json()["event_bus_backend"] == "redis"

        bus_a: RedisStreamsEventBus = app_a.state.event_bus
        bus_b: RedisStreamsEventBus = app_b.state.event_bus

        # Org A publishes seq 1 on Replica A.
        a1 = bus_a.publish(
            organization_id="org-alpha", event_type="ticket.created", payload={"n": 1}
        )
        assert a1.seq == 1

        # Org B publishes 80 events on Replica B and trims stream to exact maxlen=50.
        for i in range(80):
            bus_b.publish(organization_id="org-beta", event_type="ticket.updated", payload={"i": i})
        bus_b._client.xtrim(bus_b._stream_key("org-beta"), maxlen=50, approximate=False)  # noqa: SLF001

        # Org A publishes seq 2 on Replica B -> MUST be contiguous 2, NO false retention expiration!
        a2 = bus_b.publish(
            organization_id="org-alpha", event_type="ticket.updated", payload={"n": 2}
        )
        assert a2.seq == 2
        sub_a = bus_a.subscribe(organization_id="org-alpha", after_seq=1, include_internal=False)
        assert sub_a.resync_required is False
        got_a2 = sub_a.get(timeout=0.5)
        assert got_a2 is not None and got_a2.seq == 2
        sub_a.close()

        # Genuine retention expiration within Org B itself MUST set resync_required=True.
        sub_b = bus_a.subscribe(organization_id="org-beta", after_seq=1, include_internal=False)
        assert sub_b.resync_required is True
        assert sub_b.resync_reason == "retention_expired"
        sub_b.close()


@pytest.mark.unit
def test_live_eval_cli_returns_honest_blocked_exit_code(tmp_path: Path) -> None:
    out_file = tmp_path / "eval_blocked.json"
    code = live_eval_main(
        ["--provider", "unknown-prov", "--model", "m1", "--output", str(out_file)]
    )
    assert code == 2
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["status"] == "blocked_no_live_provider"
    assert data["reason"] == "unknown_provider:unknown-prov"

    out_openai = tmp_path / "eval_openai.json"
    with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
        code2 = live_eval_main(
            ["--provider", "openai", "--model", "gpt-4o-mini", "--output", str(out_openai)]
        )
    assert code2 == 2
    data2 = json.loads(out_openai.read_text(encoding="utf-8"))
    assert data2["status"] == "blocked_no_live_provider"
    assert data2["results"] == []


@pytest.mark.unit
def test_backup_restore_script_safety_invariants() -> None:
    script = Path(__file__).resolve().parents[3] / "scripts" / "verify_pg_backup_restore.ps1"
    content = script.read_text(encoding="utf-8")
    assert "support_platform_restore_verify" in content
    assert "pg_restore --list" in content
    assert "$createdVerifyDb" in content
    assert "PGDATABASE" in content
    assert "postgresql+psycopg://" not in content
