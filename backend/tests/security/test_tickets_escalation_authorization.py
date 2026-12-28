"""Security tests ensuring escalation cannot bypass TICKET_ASSIGN at API or service layer."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ForbiddenError
from app.core.tenant import apply_db_tenant_context
from app.core.types import TicketPriority
from app.modules.audit.models import AuditEvent
from app.modules.auth.models import User
from app.modules.tickets.models import Ticket, TicketAssignmentHistory, TicketEscalation
from app.modules.tickets.service import TicketService
from tests.conftest import auth_headers, create_org, register_and_login


def _invite_and_accept(
    client: TestClient,
    *,
    owner_token: str,
    org_id: str,
    email: str,
    role: str,
) -> tuple[str, str]:
    user = register_and_login(client, email=email)
    tok = str(user["access_token"])
    uid = str(user["user"]["id"])
    inv = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth_headers(owner_token),
        json={"email": email, "role": role},
    )
    assert inv.status_code == 201
    client.post(
        "/api/v1/invitations/accept",
        headers=auth_headers(tok),
        json={"token": str(inv.json()["invitation_token"])},
    )
    return tok, uid


@pytest.mark.security
def test_support_agent_cannot_assign_via_escalation_api_or_service(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="esc-owner@example.com")
    owner_tok = str(owner["access_token"])
    org = create_org(client, token=owner_tok, name="Esc Auth Org", slug="esc-auth-org")
    org_id = str(org["id"])

    agent_tok, agent_id = _invite_and_accept(
        client,
        owner_token=owner_tok,
        org_id=org_id,
        email="esc-agent@example.com",
        role="support_agent",
    )
    sup_tok, sup_id = _invite_and_accept(
        client,
        owner_token=owner_tok,
        org_id=org_id,
        email="esc-sup@example.com",
        role="supervisor",
    )

    t = client.post(
        f"/api/v1/organizations/{org_id}/tickets",
        headers=auth_headers(owner_tok),
        json={"subject": "Escalation RBAC", "description": "Check assignment guard."},
    )
    assert t.status_code == 201
    ticket_id = str(t.json()["id"])

    # 1. SUPPORT_AGENT attempting to assign via escalation MUST fail with 403
    denied = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/escalate",
        headers=auth_headers(agent_tok),
        json={
            "reason": "Trying to self-assign",
            "new_priority": "urgent",
            "new_assignee_id": agent_id,
        },
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "permission_denied"

    # Verify zero partial state mutation, assignment history, escalation, or audit success event
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    ticket_row = db_session.get(Ticket, ticket_id)
    assert ticket_row is not None
    assert ticket_row.priority == "normal"
    assert ticket_row.status == "open"
    assert ticket_row.assigned_to_user_id is None
    assert (
        db_session.execute(
            select(TicketAssignmentHistory).where(TicketAssignmentHistory.ticket_id == ticket_id)
        )
        .scalars()
        .all()
        == []
    )
    assert (
        db_session.execute(select(TicketEscalation).where(TicketEscalation.ticket_id == ticket_id))
        .scalars()
        .all()
        == []
    )
    assert (
        db_session.execute(
            select(AuditEvent).where(
                AuditEvent.organization_id == org_id,
                AuditEvent.target_id == ticket_id,
                AuditEvent.action == "ticket.escalated",
            )
        )
        .scalars()
        .all()
        == []
    )

    # 2. Direct TicketService invocation by SUPPORT_AGENT with new_assignee_id MUST also fail
    agent_user = db_session.get(User, agent_id)
    assert agent_user is not None
    with pytest.raises(ForbiddenError):
        TicketService().escalate_ticket(
            db_session,
            organization_id=org_id,
            ticket_id=ticket_id,
            actor=agent_user,
            reason="Direct service bypass attempt",
            new_priority=TicketPriority.URGENT,
            new_assignee_id=agent_id,
        )

    # 3. SUPPORT_AGENT CAN escalate priority without new_assignee_id
    ok_prio = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/escalate",
        headers=auth_headers(agent_tok),
        json={"reason": "Customer impact is high", "new_priority": "high"},
    )
    assert ok_prio.status_code == 200
    assert ok_prio.json()["priority"] == "high"
    assert ok_prio.json()["status"] == "waiting_for_internal_review"
    assert ok_prio.json()["assigned_to_user_id"] is None

    # 4. SUPERVISOR (has TICKET_ASSIGN) CAN escalate and assign an eligible operator
    ok_sup = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/escalate",
        headers=auth_headers(sup_tok),
        json={
            "reason": "Taking ownership for review",
            "new_priority": "urgent",
            "new_assignee_id": sup_id,
        },
    )
    assert ok_sup.status_code == 200
    assert ok_sup.json()["priority"] == "urgent"
    assert ok_sup.json()["assigned_to_user_id"] == sup_id
