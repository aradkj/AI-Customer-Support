"""Phase 7.3 tests: fail-closed production safety, readiness degradation & Compose checks."""

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings


class _DownRedisBus:
    def ping(self) -> tuple[bool, str]:
        return False, "redis_unavailable:ConnectionError"

    def total_subscriber_count(self) -> int:
        return 0


def _valid_prod_kwargs() -> dict[str, object]:
    return {
        "app_env": "production",
        "debug": False,
        "secret_key": "S9x!pQ2mL7vR4kT8nW1zB5cF6hJ0dY3e",
        "database_url": "postgresql+psycopg://app_runtime:secret@db.internal:5432/support",
        "allowed_origins": "https://support.example.com",
        "webhook_encryption_key": "W8q@nM3kP9rT2vX5zB7cF1hJ4dL6yU0a",
        "webhook_encryption_key_id": "k1",
    }


@pytest.mark.unit
def test_production_safety_rejects_unsafe_defaults_and_accepts_hardened_config() -> None:
    # Valid hardened config passes
    Settings(**_valid_prod_kwargs()).validate_production_safety()  # type: ignore[arg-type]

    # Placeholder SECRET_KEY rejected
    bad_placeholder = _valid_prod_kwargs()
    bad_placeholder["secret_key"] = "change-me-in-production-use-at-least-32-random-bytes"
    with pytest.raises(ValueError, match="SECRET_KEY"):
        Settings(**bad_placeholder).validate_production_safety()  # type: ignore[arg-type]

    # Low-entropy SECRET_KEY rejected
    bad_entropy = _valid_prod_kwargs()
    bad_entropy["secret_key"] = "a" * 40
    with pytest.raises(ValueError, match="entropy"):
        Settings(**bad_entropy).validate_production_safety()  # type: ignore[arg-type]

    # SQLite rejected in production
    bad_db = _valid_prod_kwargs()
    bad_db["database_url"] = "sqlite:///./prod.db"
    with pytest.raises(ValueError, match="PostgreSQL"):
        Settings(**bad_db).validate_production_safety()  # type: ignore[arg-type]

    # Wildcard CORS rejected in production
    bad_cors = _valid_prod_kwargs()
    bad_cors["allowed_origins"] = "*"
    with pytest.raises(ValueError, match="wildcard"):
        Settings(**bad_cors).validate_production_safety()  # type: ignore[arg-type]


@pytest.mark.integration
def test_readiness_probe_returns_503_when_redis_or_db_unavailable(client: TestClient) -> None:
    app = client.app
    orig_bus = app.state.event_bus  # type: ignore[union-attr]
    orig_backend = app.state.settings.event_bus_backend  # type: ignore[union-attr]

    # 1. Healthy baseline
    r_ok = client.get("/api/v1/ready")
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "ok"

    # 2. Redis unavailable -> HTTP 503 degraded
    app.state.event_bus = _DownRedisBus()  # type: ignore[union-attr]
    app.state.settings.event_bus_backend = "redis"  # type: ignore[union-attr]
    try:
        r_redis_down = client.get("/api/v1/ready")
        assert r_redis_down.status_code == 503
        body = r_redis_down.json()
        assert body["status"] == "degraded"
        assert body["dependencies"]["event_bus"]["status"] == "unavailable"
    finally:
        app.state.event_bus = orig_bus  # type: ignore[union-attr]
        app.state.settings.event_bus_backend = orig_backend  # type: ignore[union-attr]

    # 3. Database unavailable -> HTTP 503 degraded
    with patch(
        "app.api.v1.health.check_database_connectivity",
        return_value=(False, "error:OperationalError"),
    ):
        r_db_down = client.get("/api/v1/ready")
        assert r_db_down.status_code == 503
        body = r_db_down.json()
        assert body["status"] == "degraded"
        assert body["dependencies"]["database"]["status"] == "unavailable"


@pytest.mark.unit
def test_docker_compose_enables_redis_aof_readiness_probe_and_event_bus() -> None:
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    assert "--appendonly" in compose
    assert "/api/v1/ready" in compose
    assert "EVENT_BUS_BACKEND" in compose
