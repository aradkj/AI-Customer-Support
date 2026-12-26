"""Unit tests for standardized error handling."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.errors import NotFoundError, PolicyViolationError, register_exception_handlers


@pytest.mark.unit
def test_app_error_returns_standardized_payload() -> None:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/missing")
    def missing() -> None:
        raise NotFoundError("Document not found.", details={"document_id": "doc_123"})

    @app.get("/blocked")
    def blocked() -> None:
        raise PolicyViolationError("Cloud fallback forbidden by organization policy.")

    client = TestClient(app)

    resp = client.get("/missing")
    assert resp.status_code == 404
    body = resp.json()["error"]
    assert body["code"] == "not_found"
    assert body["message"] == "Document not found."
    assert body["details"] == {"document_id": "doc_123"}
    assert "request_id" in body

    blocked_resp = client.get("/blocked")
    assert blocked_resp.status_code == 403
    assert blocked_resp.json()["error"]["code"] == "policy_violation"


@pytest.mark.unit
def test_validation_error_returns_standardized_422_payload() -> None:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/items/{item_id}")
    def get_item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    client = TestClient(app)
    resp = client.get("/items/not-an-int")
    assert resp.status_code == 422
    body = resp.json()["error"]
    assert body["code"] == "request_validation_error"
    assert body["details"]["errors"]


@pytest.mark.unit
def test_unexpected_error_returns_standardized_500_without_leaking_details() -> None:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("sensitive internal stack message")

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/boom")
    assert resp.status_code == 500
    body = resp.json()["error"]
    assert body["code"] == "internal_error"
    assert "sensitive" not in body["message"]
