"""Integration tests for root, liveness, and readiness endpoints."""

import pytest
from fastapi.testclient import TestClient


@pytest.mark.integration
def test_root_returns_service_metadata(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "AI Customer Support Platform"
    assert body["environment"] == "testing"
    assert body["docs"] == "/api/v1/docs"


@pytest.mark.integration
def test_health_endpoint_sets_request_id_header(client: TestClient) -> None:
    resp = client.get("/api/v1/health", headers={"X-Request-ID": "trace-001"})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "trace-001"
    body = resp.json()
    assert body["status"] == "ok"
    assert body["environment"] == "testing"


@pytest.mark.integration
def test_ready_endpoint_reports_database_ok(client: TestClient) -> None:
    resp = client.get("/api/v1/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["dependencies"]["database"]["status"] == "ok"
