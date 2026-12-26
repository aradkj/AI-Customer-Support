"""Unit tests for structured logging formatters."""

import json
import logging

import pytest

from app.core.logging import JsonFormatter, TextFormatter, request_id_ctx


@pytest.mark.unit
def test_json_formatter_includes_request_id_and_extra_fields() -> None:
    token = request_id_ctx.set("req-abc-123")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="Test message",
            args=(),
            exc_info=None,
        )
        record.org_id = "org-1"
        rendered = JsonFormatter().format(record)
        parsed = json.loads(rendered)
        assert parsed["level"] == "INFO"
        assert parsed["message"] == "Test message"
        assert parsed["request_id"] == "req-abc-123"
        assert parsed["org_id"] == "org-1"
    finally:
        request_id_ctx.reset(token)


@pytest.mark.unit
def test_text_formatter_includes_request_id() -> None:
    token = request_id_ctx.set("req-xyz-789")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.WARNING,
            pathname=__file__,
            lineno=20,
            msg="Warning message",
            args=(),
            exc_info=None,
        )
        rendered = TextFormatter().format(record)
        assert "WARNING" in rendered
        assert "req-xyz-789" in rendered
        assert "Warning message" in rendered
    finally:
        request_id_ctx.reset(token)
