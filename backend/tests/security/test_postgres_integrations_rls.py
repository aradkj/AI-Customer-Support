"""PostgreSQL FORCE ROW LEVEL SECURITY verification for Phase 6 integration tables."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.integrations.models import (
    IntegrationInstance,
    WebhookDelivery,
    WebhookReplayNonce,
)
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.security
def test_postgres_integrations_rls_isolation(client: TestClient, db_session: Session) -> None:
    if db_session.bind is None or db_session.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL FORCE RLS test requires live PostgreSQL")

    oa = register_and_login(client, email="intpg-a@example.com")
    tok_a = str(oa["access_token"])
    org_a = create_org(client, token=tok_a, name="Int PG A", slug="int-pg-a")
    org_a_id = str(org_a["id"])

    ob = register_and_login(client, email="intpg-b@example.com")
    tok_b = str(ob["access_token"])
    org_b = create_org(client, token=tok_b, name="Int PG B", slug="int-pg-b")
    org_b_id = str(org_b["id"])

    created = client.post(
        f"/api/v1/organizations/{org_a_id}/integrations",
        headers=auth_headers(tok_a),
        json={"provider_type": "reference_echo", "name": "Echo A"},
    )
    assert created.status_code == 201
    inst_id = str(created.json()["id"])

    client.post(
        f"/api/v1/organizations/{org_a_id}/integrations/{inst_id}/test-event",
        headers=auth_headers(tok_a),
        json={"event_type": "ticket.created"},
    )

    apply_db_tenant_context(db_session, org_id=org_b_id, bypass_rls=False)
    for model in (IntegrationInstance, WebhookDelivery, WebhookReplayNonce):
        rows = db_session.execute(select(model)).scalars().all()
        assert all(r.organization_id == org_b_id for r in rows)

    db_session.add(
        IntegrationInstance(
            organization_id=org_a_id,
            provider_type="reference_echo",
            name="Cross-tenant spoof",
        )
    )
    with pytest.raises(ProgrammingError):
        db_session.flush()
    db_session.rollback()
