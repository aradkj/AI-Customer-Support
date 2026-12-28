"""PostgreSQL FORCE ROW LEVEL SECURITY verification for Phase 5 ticketing tables."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.tickets.models import (
    Ticket,
    TicketAssignmentHistory,
    TicketEscalation,
    TicketMessage,
)
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.security
def test_postgres_tickets_rls_isolation(client: TestClient, db_session: Session) -> None:
    if db_session.bind is None or db_session.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL FORCE RLS test requires live PostgreSQL")

    owner_a = register_and_login(client, email="tpg-a@example.com")
    tok_a = str(owner_a["access_token"])
    org_a = create_org(client, token=tok_a, name="Ticket PG A", slug="ticket-pg-a")
    org_a_id = str(org_a["id"])

    owner_b = register_and_login(client, email="tpg-b@example.com")
    tok_b = str(owner_b["access_token"])
    org_b = create_org(client, token=tok_b, name="Ticket PG B", slug="ticket-pg-b")
    org_b_id = str(org_b["id"])

    t_a = client.post(
        f"/api/v1/organizations/{org_a_id}/tickets",
        headers=auth_headers(tok_a),
        json={"subject": "Org A Ticket", "description": "Secret A"},
    )
    assert t_a.status_code == 201
    t_a_id = str(t_a.json()["id"])

    client.post(
        f"/api/v1/organizations/{org_a_id}/tickets/{t_a_id}/assign",
        headers=auth_headers(tok_a),
        json={"assignee_user_id": str(owner_a["user"]["id"])},
    )
    client.post(
        f"/api/v1/organizations/{org_a_id}/tickets/{t_a_id}/escalate",
        headers=auth_headers(tok_a),
        json={"reason": "High priority review"},
    )

    # Under Org B tenant context, ZERO Org A rows are visible across all 4 tables.
    apply_db_tenant_context(db_session, org_id=org_b_id, bypass_rls=False)
    for model in (Ticket, TicketMessage, TicketAssignmentHistory, TicketEscalation):
        rows = db_session.execute(select(model)).scalars().all()
        assert all(r.organization_id == org_b_id for r in rows)

    # Direct unscoped insert with wrong tenant context MUST fail under FORCE RLS.
    db_session.add(
        Ticket(
            organization_id=org_a_id,
            ticket_number="SUP-999999",
            subject="Cross-tenant spoof",
            description="Should be blocked by PostgreSQL FORCE RLS",
        )
    )
    with pytest.raises(ProgrammingError):
        db_session.flush()
    db_session.rollback()
