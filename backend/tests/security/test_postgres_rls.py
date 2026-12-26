"""PostgreSQL Row-Level Security (RLS) enforcement tests.

Runs against a real PostgreSQL instance when TEST_DATABASE_URL points to PostgreSQL
(configured as a pgvector/pgvector:pg16 service container in GitHub Actions CI).
Explicitly skipped on SQLite.
"""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.organizations.models import Organization, OrganizationMembership
from tests.conftest import create_org, register_and_login

_IS_POSTGRES = os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql")


@pytest.mark.security
@pytest.mark.skipif(not _IS_POSTGRES, reason="Requires live PostgreSQL (runs in CI service)")
def test_postgres_rls_enforces_tenant_isolation_and_resets_on_commit(
    client: TestClient, db_session: Session
) -> None:
    alice = register_and_login(client, email="rls-alice@example.com")
    bob = register_and_login(client, email="rls-bob@example.com")
    org_a = create_org(client, token=str(alice["access_token"]), name="RLS Org A", slug="rls-org-a")
    org_b = create_org(client, token=str(bob["access_token"]), name="RLS Org B", slug="rls-org-b")
    org_a_id = str(org_a["id"])
    org_b_id = str(org_b["id"])

    # With NO tenant context set, FORCE RLS must return 0 organizations.
    db_session.rollback()
    rows_none = db_session.execute(select(Organization)).scalars().all()
    assert rows_none == []

    # Scoped to Org A, only Org A and Org A memberships are visible.
    apply_db_tenant_context(db_session, org_id=org_a_id, bypass_rls=False)
    orgs_a = db_session.execute(select(Organization)).scalars().all()
    assert [o.id for o in orgs_a] == [org_a_id]
    members_a = db_session.execute(select(OrganizationMembership)).scalars().all()
    assert all(m.organization_id == org_a_id for m in members_a)

    # Commit MUST clear transaction-local app.current_org_id so pooled connections cannot leak.
    db_session.commit()
    rows_after_commit = db_session.execute(select(Organization)).scalars().all()
    assert rows_after_commit == []

    # Scoped to Org B, attempting to read Org A returns empty.
    apply_db_tenant_context(db_session, org_id=org_b_id, bypass_rls=False)
    assert (
        db_session.execute(select(Organization).where(Organization.id == org_a_id)).first() is None
    )
    assert (
        db_session.execute(
            text("SELECT count(*) FROM organizations WHERE id = :id"), {"id": org_a_id}
        ).scalar_one()
        == 0
    )
    db_session.rollback()
