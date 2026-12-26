"""PostgreSQL FORCE RLS tests for all Phase 3 tenant-owned tables.

Runs against live ``pgvector/pgvector:pg16`` under non-superuser ``app_runtime`` role in CI.
Explicitly skipped on SQLite.
"""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.providers.models import AIUsageEvent, EmbeddingReindexJob, OrganizationAIConfig
from tests.conftest import auth_headers, create_org, register_and_login

_IS_POSTGRES = os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql")


@pytest.mark.security
@pytest.mark.skipif(
    not _IS_POSTGRES,
    reason="Requires live pgvector/pgvector:pg16 PostgreSQL instance (runs in CI)",
)
def test_postgres_rls_isolates_all_phase3_tables(client: TestClient, db_session: Session) -> None:
    alice = register_and_login(client, email="pgrls3-alice@example.com")
    bob = register_and_login(client, email="pgrls3-bob@example.com")
    alice_tok = str(alice["access_token"])
    bob_tok = str(bob["access_token"])

    org_a = create_org(client, token=alice_tok, name="PG3 Org A", slug="pg3-org-a")
    org_b = create_org(client, token=bob_tok, name="PG3 Org B", slug="pg3-org-b")
    org_a_id = str(org_a["id"])
    org_b_id = str(org_b["id"])

    client.put(
        f"/api/v1/organizations/{org_a_id}/ai/config",
        headers=auth_headers(alice_tok),
        json={
            "preferred_chat_provider": "ollama",
            "preferred_chat_model": "llama3.2",
            "preferred_embedding_provider": "ollama",
            "preferred_embedding_model": "nomic-embed-text",
            "allowed_providers": ["ollama"],
        },
    )
    apply_db_tenant_context(db_session, org_id=org_a_id, bypass_rls=False)
    db_session.add(
        AIUsageEvent(
            organization_id=org_a_id,
            provider_id="ollama",
            model_id="llama3.2",
            capability="chat",
            locality="local",
            routing_decision_id="00000000-0000-0000-0000-000000000001",
            latency_ms=10.0,
        )
    )
    db_session.add(
        EmbeddingReindexJob(
            organization_id=org_a_id,
            target_provider="ollama",
            target_model="nomic-embed-text",
            target_dimensions=768,
            status="succeeded",
        )
    )
    db_session.commit()

    # Org B context and empty context must see ZERO rows from Org A across all 3 Phase 3 tables.
    for ctx_org in ("", org_b_id):
        apply_db_tenant_context(db_session, org_id=ctx_org, bypass_rls=False)
        for model in (OrganizationAIConfig, AIUsageEvent, EmbeddingReindexJob):
            assert db_session.execute(select(model)).scalars().all() == [], (
                f"RLS leak on {model.__tablename__} for ctx={ctx_org!r}"
            )
        db_session.rollback()
