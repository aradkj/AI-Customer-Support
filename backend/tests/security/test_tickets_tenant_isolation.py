"""Security tests for ticket tenant isolation, RBAC, customer ownership & note privacy."""

import pytest
from fastapi.testclient import TestClient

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
def test_ticket_cross_tenant_customer_and_rbac_isolation(client: TestClient) -> None:
    owner_a = register_and_login(client, email="tsec-oa@example.com")
    tok_a = str(owner_a["access_token"])
    org_a = create_org(client, token=tok_a, name="Ticket Org A", slug="ticket-org-a")
    org_a_id = str(org_a["id"])

    owner_b = register_and_login(client, email="tsec-ob@example.com")
    tok_b = str(owner_b["access_token"])
    uid_b = str(owner_b["user"]["id"])
    org_b = create_org(client, token=tok_b, name="Ticket Org B", slug="ticket-org-b")
    org_b_id = str(org_b["id"])

    c1_tok, _c1_id = _invite_and_accept(
        client, owner_token=tok_a, org_id=org_a_id, email="tsec-c1@example.com", role="viewer"
    )
    c2_tok, c2_id = _invite_and_accept(
        client, owner_token=tok_a, org_id=org_a_id, email="tsec-c2@example.com", role="viewer"
    )
    agent_tok, _ = _invite_and_accept(
        client,
        owner_token=tok_a,
        org_id=org_a_id,
        email="tsec-agent@example.com",
        role="support_agent",
    )

    # Customer 1 creates a ticket in Org A
    t = client.post(
        f"/api/v1/organizations/{org_a_id}/tickets",
        headers=auth_headers(c1_tok),
        json={"subject": "Account Access", "description": "Cannot access my invoice."},
    )
    assert t.status_code == 201
    ticket_id = str(t.json()["id"])

    # Cross-tenant owner B cannot read or mutate Org A ticket
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/tickets/{ticket_id}",
            headers=auth_headers(tok_b),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/tickets/{ticket_id}",
            headers=auth_headers(tok_b),
        ).status_code
        == 404
    )

    # Customer 2 cannot read or reopen Customer 1's ticket
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/tickets/{ticket_id}",
            headers=auth_headers(c2_tok),
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/tickets/{ticket_id}/messages",
            headers=auth_headers(c2_tok),
            json={"content": "Snooping"},
        ).status_code
        == 403
    )

    # Viewer cannot list all org tickets, view history, or add internal notes
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/tickets",
            headers=auth_headers(c1_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/tickets/{ticket_id}/history",
            headers=auth_headers(c1_tok),
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/tickets/{ticket_id}/internal-notes",
            headers=auth_headers(c1_tok),
            json={"content": "Not allowed"},
        ).status_code
        == 403
    )

    # Support agent cannot assign tickets (TICKET_ASSIGN reserved for supervisor+)
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/tickets/{ticket_id}/assign",
            headers=auth_headers(agent_tok),
            json={"assignee_user_id": c2_id},
        ).status_code
        == 403
    )

    # Cross-org user and viewer cannot be assigned to a ticket
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/tickets/{ticket_id}/assign",
            headers=auth_headers(tok_a),
            json={"assignee_user_id": uid_b},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/tickets/{ticket_id}/assign",
            headers=auth_headers(tok_a),
            json={"assignee_user_id": c2_id},
        ).status_code
        == 400
    )
