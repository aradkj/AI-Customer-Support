"""Phase 7.3 & 7.3.1 tests: strict production DB URL allowlisting, startup-path enforcement,
readiness degradation, and Docker Compose checks."""

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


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

    # DEBUG=true rejected
    bad_debug = _valid_prod_kwargs()
    bad_debug["debug"] = True
    with pytest.raises(ValueError, match="DEBUG"):
        Settings(**bad_debug).validate_production_safety()  # type: ignore[arg-type]

    # Wildcard CORS rejected in production
    bad_cors = _valid_prod_kwargs()
    bad_cors["allowed_origins"] = "*"
    with pytest.raises(ValueError, match="wildcard"):
        Settings(**bad_cors).validate_production_safety()  # type: ignore[arg-type]


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "not-a-valid-url",
        "sqlite:///./prod.db",
        "sqlite:///:memory:",
        "mysql://root:SuperSecretPw123@db.internal:3306/support",
        "mysql+pymysql://root:SuperSecretPw123@db.internal:3306/support",
        "mariadb://root:SuperSecretPw123@db.internal:3306/support",
        "mssql+pyodbc://sa:SuperSecretPw123@db.internal:1433/support",
        "oracle+cx_oracle://u:SuperSecretPw123@db.internal:1521/support",
        "postgresql://user:SuperSecretPw123@db.internal:5432/support",
        "postgresql+psycopg2://user:SuperSecretPw123@db.internal:5432/support",
        "postgresql+asyncpg://user:SuperSecretPw123@db.internal:5432/support",
        "unknown+driver://user:SuperSecretPw123@db.internal:5432/support",
        "postgresql+psycopg:///support",
        "postgresql+psycopg://user:SuperSecretPw123@db.internal:5432/",
    ],
)
def test_production_database_url_strict_allowlist_and_secret_redaction(bad_url: str) -> None:
    kwargs = _valid_prod_kwargs()
    kwargs["database_url"] = bad_url
    with pytest.raises(ValueError) as exc_info:
        Settings(**kwargs).validate_production_safety()  # type: ignore[arg-type]
    msg = str(exc_info.value)
    assert "SuperSecretPw123" not in msg
    assert "db.internal" not in msg


@pytest.mark.unit
def test_malformed_database_url_suppresses_chained_exception_and_redacts_traceback() -> None:
    import traceback

    fake_user = "FakeLeakedUser99"
    fake_pass = "FakeLeakedPass!98765"
    fake_host = "secret-db.internal.invalid"
    kwargs = _valid_prod_kwargs()
    # Invalid port triggers SQLAlchemy make_url() ArgumentError/ValueError containing raw URL.
    kwargs["database_url"] = (
        f"postgresql+psycopg://{fake_user}:{fake_pass}@{fake_host}:notaport/support"
    )
    with pytest.raises(ValueError) as exc_info:
        Settings(**kwargs).validate_production_safety()  # type: ignore[arg-type]

    exc = exc_info.value
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True
    rendered = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    for secret in (fake_user, fake_pass, fake_host):
        assert secret not in str(exc)
        assert secret not in rendered


@pytest.mark.unit
def test_create_app_enforces_production_validation_before_engine_creation() -> None:
    kwargs = _valid_prod_kwargs()
    kwargs["database_url"] = "mysql://user:TopSecretPass@db.internal:3306/support"
    injected = Settings(**kwargs)  # type: ignore[arg-type]

    with (
        patch("app.main.build_engine") as mock_build_engine,
        pytest.raises(ValueError, match="postgresql\\+psycopg"),
    ):
        create_app(settings=injected)
    mock_build_engine.assert_not_called()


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
