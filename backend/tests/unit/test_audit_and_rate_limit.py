"""Unit tests for audit metadata sanitization and rate limiting."""

import pytest

from app.core.errors import TooManyRequestsError
from app.core.rate_limit import InMemoryRateLimiter
from app.modules.audit.service import sanitize_metadata


@pytest.mark.unit
def test_sanitize_metadata_redacts_secret_keys_recursively() -> None:
    raw = {
        "role": "org_admin",
        "password": "plain-password",
        "nested": {"invitation_token": "raw-tok", "api_key": "sk-123", "safe": "ok"},
    }
    cleaned = sanitize_metadata(raw)
    assert cleaned["role"] == "org_admin"
    assert cleaned["password"] == "[REDACTED]"
    assert cleaned["nested"]["invitation_token"] == "[REDACTED]"
    assert cleaned["nested"]["api_key"] == "[REDACTED]"
    assert cleaned["nested"]["safe"] == "ok"


@pytest.mark.unit
def test_in_memory_rate_limiter_blocks_over_limit() -> None:
    limiter = InMemoryRateLimiter()
    limiter.check("login:1.2.3.4", max_requests=2, window_seconds=60)
    limiter.check("login:1.2.3.4", max_requests=2, window_seconds=60)
    with pytest.raises(TooManyRequestsError):
        limiter.check("login:1.2.3.4", max_requests=2, window_seconds=60)
    # Different key is unaffected
    limiter.check("login:5.6.7.8", max_requests=2, window_seconds=60)
