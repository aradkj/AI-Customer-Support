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
