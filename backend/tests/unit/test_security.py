"""Unit tests for password hashing, JWT access tokens, and opaque tokens."""

from datetime import timedelta

import jwt
import pytest

from app.core.config import Settings
from app.core.errors import UnauthorizedError
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
)


@pytest.mark.unit
def test_password_hash_and_verify() -> None:
    hashed = hash_password("MySecurePass#2026")
    assert hashed.startswith("scrypt$")
    assert "MySecurePass" not in hashed
    assert verify_password("MySecurePass#2026", hashed) is True
    assert verify_password("WrongPassword", hashed) is False
    assert verify_password("", hashed) is False
    assert verify_password("anything", "invalid-hash-format") is False


@pytest.mark.unit
def test_password_hash_uses_unique_salt() -> None:
    h1 = hash_password("SamePassword123!")
    h2 = hash_password("SamePassword123!")
    assert h1 != h2


@pytest.mark.unit
def test_jwt_create_and_decode_valid_token() -> None:
    settings = Settings(secret_key="a-unit-test-secret-key-at-least-32-bytes")
    token, jti, _ = create_access_token(
        subject="user-123",
        platform_role="user",
        settings=settings,
    )
    payload = decode_access_token(token, settings)
    assert payload["sub"] == "user-123"
    assert payload["role"] == "user"
    assert payload["jti"] == jti
    assert payload["type"] == "access"


@pytest.mark.unit
def test_jwt_rejects_expired_and_tampered_tokens() -> None:
    settings = Settings(secret_key="a-unit-test-secret-key-at-least-32-bytes")
    expired, _, _ = create_access_token(
        subject="user-123",
        platform_role="user",
        settings=settings,
        expires_delta=timedelta(seconds=-10),
    )
    with pytest.raises(UnauthorizedError, match="expired"):
        decode_access_token(expired, settings)

    other_settings = Settings(secret_key="a-different-secret-key-at-least-32-bytes")
    forged, _, _ = create_access_token(
        subject="user-123",
        platform_role="platform_admin",
        settings=other_settings,
    )
    with pytest.raises(UnauthorizedError, match="Invalid"):
        decode_access_token(forged, settings)

    wrong_type = jwt.encode(
        {"sub": "u", "iat": 1000, "exp": 9999999999, "jti": "1", "type": "refresh"},
        settings.secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(UnauthorizedError, match="token type"):
        decode_access_token(wrong_type, settings)


@pytest.mark.unit
def test_opaque_token_hashing_is_deterministic_and_non_reversible() -> None:
    raw = generate_opaque_token()
    assert len(raw) >= 40
    assert hash_token(raw) == hash_token(raw)
    assert hash_token(raw) != raw
