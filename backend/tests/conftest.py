"""Shared pytest fixtures for backend unit and integration tests."""

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Provide isolated test settings backed by a temporary SQLite database."""
    db_file = tmp_path / "test_support.db"
    return Settings(
        app_env="testing",
        debug=False,
        log_level="WARNING",
        log_format="json",
        secret_key="test-secret-key-at-least-32-bytes-long",
        database_url=f"sqlite:///{db_file.as_posix()}",
        document_storage_path=(tmp_path / "uploads").as_posix(),
    )


@pytest.fixture
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient wired to isolated test settings."""
    app = create_app(settings=test_settings)
    with TestClient(app) as test_client:
        yield test_client
