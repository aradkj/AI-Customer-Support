"""PostgreSQL FORCE RLS verification for all Phase 4 agent & conversation tables.

Runs against live ``pgvector/pgvector:pg16`` under non-superuser ``app_runtime`` role in CI.
Explicitly skipped on SQLite.
"""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.agent.models import AgentExecution, Conversation, ConversationMessage
from tests.conftest import auth_headers, create_org, register_and_login

_IS_POSTGRES = os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql")


@pytest.mark.security
@pytest.mark.skipif(
    not _IS_POSTGRES,
    reason="Requires live pgvector/pgvector:pg16 PostgreSQL instance (runs in CI)",
)
def test_postgres_rls_isolates_all_phase4_tables(client: TestClient, db_session: Session) -> None:
    alice = register_and_login(client, email="pgrls4-alice@example.com")
    bob = register_and_login(client, email="pgrls4-bob@example.com")
    alice_tok = str(alice["access_token"])
    bob_tok = str(bob["access_token"])

    org_a = create_org(client, token=alice_tok, name="PG4 Org A", slug="pg4-org-a")
    org_b = create_org(client, token=bob_tok, name="PG4 Org B", slug="pg4-org-b")
    org_a_id = str(org_a["id"])
    org_b_id = str(org_b["id"])

    conv_a = client.post(
        f"/api/v1/organizations/{org_a_id}/conversations",
        headers=auth_headers(alice_tok),
        json={"subject": "PG4 Private"},
    ).json()
    client.post(
        f"/api/v1/organizations/{org_a_id}/conversations/{conv_a['id']}/messages",
        headers=auth_headers(alice_tok),
        json={"message": "help"},
    )

    for ctx_org in ("", org_b_id):
        apply_db_tenant_context(db_session, org_id=ctx_org, bypass_rls=False)
        for model in (Conversation, ConversationMessage, AgentExecution):
            assert db_session.execute(select(model)).scalars().all() == [], (
                f"RLS leak on {model.__tablename__} for ctx={ctx_org!r}"
            )
        db_session.rollback()
