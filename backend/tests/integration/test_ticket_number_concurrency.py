"""Integration tests for atomic per-organization ticket-number allocation."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.auth.models import User
from app.modules.tickets.service import TicketService
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.integration
def test_atomic_ticket_number_allocation_per_org_and_rollback_safety(
    client: TestClient,
    db_session: Session,
) -> None:
    oa = register_and_login(client, email="num-oa@example.com")
    tok_a = str(oa["access_token"])
    uid_a = str(oa["user"]["id"])
    org_a = create_org(client, token=tok_a, name="Num Org A", slug="num-org-a")
    org_a_id = str(org_a["id"])

    ob = register_and_login(client, email="num-ob@example.com")
    tok_b = str(ob["access_token"])
    org_b = create_org(client, token=tok_b, name="Num Org B", slug="num-org-b")
    org_b_id = str(org_b["id"])

    nums_a = [
        client.post(
            f"/api/v1/organizations/{org_a_id}/tickets",
            headers=auth_headers(tok_a),
            json={"subject": f"Ticket A{i}", "description": "Body"},
        ).json()["ticket_number"]
        for i in range(1, 5)
    ]
    assert nums_a == ["SUP-000001", "SUP-000002", "SUP-000003", "SUP-000004"]

    # Independent counter for Org B
    num_b1 = client.post(
        f"/api/v1/organizations/{org_b_id}/tickets",
        headers=auth_headers(tok_b),
        json={"subject": "Ticket B1", "description": "Body"},
    ).json()["ticket_number"]
    assert num_b1 == "SUP-000001"

    # Rolled-back allocation leaves counter clean (no skipped/corrupted number)
    svc = TicketService()
    apply_db_tenant_context(db_session, org_id=org_a_id, bypass_rls=False)
    allocated_before_rollback = svc._allocate_ticket_number(db_session, org_a_id)
    assert allocated_before_rollback == "SUP-000005"
    db_session.rollback()

    next_a = client.post(
        f"/api/v1/organizations/{org_a_id}/tickets",
        headers=auth_headers(tok_a),
        json={"subject": "Ticket A5", "description": "After rollback"},
    ).json()["ticket_number"]
    assert next_a == "SUP-000005"

    # Verify user row exists for sanity
    assert db_session.get(User, uid_a) is not None
