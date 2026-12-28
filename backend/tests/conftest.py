"""Shared pytest fixtures for backend unit, integration, and security tests."""

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.ai.embeddings import DeterministicTestEmbeddingProvider
from app.core.config import Settings
from app.core.database import Base
from app.main import create_app
from app.modules.agent import models as _agent_models  # noqa: F401
from app.modules.audit import models as _audit_models  # noqa: F401
from app.modules.auth import models as _auth_models  # noqa: F401
from app.modules.documents import models as _doc_models  # noqa: F401
from app.modules.integrations import models as _integration_models  # noqa: F401
from app.modules.knowledge import models as _knowledge_models  # noqa: F401
from app.modules.organizations import models as _org_models  # noqa: F401
from app.modules.providers import models as _provider_models  # noqa: F401
from app.modules.tickets import models as _ticket_models  # noqa: F401


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Provide isolated test settings backed by SQLite or CI PostgreSQL."""
    external_url = os.environ.get("TEST_DATABASE_URL")
    db_url = external_url or f"sqlite:///{(tmp_path / 'test_support.db').as_posix()}"
    return Settings(
        app_env="testing",
        debug=False,
        log_level="WARNING",
        log_format="json",
        secret_key="test-secret-key-at-least-32-bytes-long",
        database_url=db_url,
        document_storage_path=(tmp_path / "uploads").as_posix(),
        auth_rate_limit_requests=200,
        auth_rate_limit_window_seconds=60,
    )


@pytest.fixture
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient with a clean schema for every test."""
    app = create_app(
        settings=test_settings,
        embedding_provider=DeterministicTestEmbeddingProvider(dimensions=64),
    )
    engine = app.state.engine

    if engine.dialect.name == "sqlite":
        Base.metadata.create_all(bind=engine)
    else:
        # On PostgreSQL (CI), Alembic migrations create the schema + RLS policies.
        # Clean rows between tests while bypassing RLS for fixture teardown only.
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('app.rls_bypass', 'true', true)"))
            for tbl in (
                "webhook_replay_nonces",
                "webhook_deliveries",
                "integration_instances",
                "ticket_escalations",
                "ticket_assignment_history",
                "ticket_messages",
                "tickets",
                "ticket_counters",
                "agent_executions",
                "conversation_messages",
                "conversations",
                "embedding_reindex_jobs",
                "ai_usage_events",
                "organization_ai_configs",
                "chunk_embeddings",
                "document_chunks",
                "collection_documents",
                "knowledge_collections",
                "document_processing_jobs",
                "document_versions",
                "documents",
                "audit_events",
                "organization_invitations",
                "organization_memberships",
                "organizations",
                "refresh_tokens",
                "users",
            ):
                conn.execute(text(f"DELETE FROM {tbl}"))

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db_session(client: TestClient) -> Generator[Session, None, None]:
    """Yield a raw SQLAlchemy session bound to the test client's database."""
    session = client.app.state.session_factory()  # type: ignore[attr-defined]
    try:
        yield session
    finally:
        session.close()


def register_and_login(
    client: TestClient,
    *,
    email: str,
    password: str = "StrongPassword123!",
    full_name: str = "Test User",
) -> dict[str, object]:
    """Helper to register a user and return the login token pair payload."""
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return login.json()  # type: ignore[no-any-return]


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def create_org(
    client: TestClient,
    *,
    token: str,
    name: str,
    slug: str,
    policy: str = "LOCAL_ONLY",
    restricted_categories: list[str] | None = None,
    allow_redacted: bool = False,
) -> dict[str, object]:
    resp = client.post(
        "/api/v1/organizations",
        headers=auth_headers(token),
        json={
            "name": name,
            "slug": slug,
            "data_transfer_policy": policy,
            "restricted_data_categories": restricted_categories or [],
            "allow_redacted_cloud_fallback": allow_redacted,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()  # type: ignore[no-any-return]
