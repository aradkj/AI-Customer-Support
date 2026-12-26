"""Unit tests for application configuration and production safety checks."""

import pytest

from app.core.config import Settings


@pytest.mark.unit
def test_cors_origins_parses_comma_separated_list() -> None:
    settings = Settings(allowed_origins="http://localhost:5173, https://app.example.com ")
    assert settings.cors_origins == ["http://localhost:5173", "https://app.example.com"]


@pytest.mark.unit
def test_log_level_normalization_and_validation() -> None:
    settings = Settings(log_level=" debug ")
    assert settings.log_level == "DEBUG"

    with pytest.raises(ValueError, match="log_level"):
        Settings(log_level="verbose")


@pytest.mark.unit
def test_api_prefix_always_starts_with_slash_and_strips_trailing() -> None:
    settings = Settings(api_v1_prefix="api/v1/")
    assert settings.api_v1_prefix == "/api/v1"


@pytest.mark.unit
def test_production_rejects_default_secret_key() -> None:
    settings = Settings(app_env="production")
    with pytest.raises(ValueError, match="SECRET_KEY"):
        settings.validate_production_safety()


@pytest.mark.unit
def test_production_rejects_debug_mode() -> None:
    settings = Settings(
        app_env="production",
        secret_key="a-real-production-secret-key-value-32b",
        debug=True,
    )
    with pytest.raises(ValueError, match="DEBUG"):
        settings.validate_production_safety()
