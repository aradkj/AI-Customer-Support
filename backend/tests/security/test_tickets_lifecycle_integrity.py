"""Lifecycle integrity & active-conversation-lock tests for tickets (Phase 5.1)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.tickets.models import Ticket
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.security
def test_resolved_and_closed_escalation_blocked_and_conversation_lock_maintained(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="life-owner@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="Lifecycle Org", slug="lifecycle-org")
    org_id = str(org["id"])

    conv = client.post(
        f"/api/v1/organizations/{org_id}/conversations",
        headers=auth_headers(tok),
        json={"subject": "Lock Test"},
    ).json()
    conv_id = str(conv["id"])

    # Create first ticket linked to conversation -> acquires active_conversation_lock
    t1 = client.post(
        f"/api/v1/organizations/{org_id}/tickets",
        headers=auth_headers(tok),
        json={
            "subject": "First Ticket",
            "description": "Initial request",
            "conversation_id": conv_id,
        },
    )
    assert t1.status_code == 201
    t1_id = str(t1.json()["id"])

    # Duplicate customer ticket against same active conversation -> 409 (NOT 500)
    dup = client.post(
        f"/api/v1/organizations/{org_id}/tickets",
        headers=auth_headers(tok),
        json={
            "subject": "Duplicate Active Ticket",
            "description": "Should conflict",
            "conversation_id": conv_id,
        },
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "active_conversation_ticket_conflict"

    # Escalating while already waiting_for_internal_review updates priority cleanly
    e1 = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{t1_id}/escalate",
        headers=auth_headers(tok),
        json={"reason": "Initial escalation", "new_priority": "high"},
    )
    assert e1.status_code == 200
    assert e1.json()["status"] == "waiting_for_internal_review"
    e2 = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{t1_id}/escalate",
        headers=auth_headers(tok),
        json={"reason": "Bump to urgent", "new_priority": "urgent"},
    )
    assert e2.status_code == 200
    assert e2.json()["priority"] == "urgent"
    assert e2.json()["status"] == "waiting_for_internal_review"

    # Resolve releases active_conversation_lock
    res = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{t1_id}/resolve",
        headers=auth_headers(tok),
        json={"reason": "Resolved"},
    )
    assert res.status_code == 200
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    t1_row = db_session.get(Ticket, t1_id)
    assert t1_row is not None
    assert t1_row.active_conversation_lock is None

    # Escalating a RESOLVED ticket MUST return 409 and NOT silently reopen
    esc_resolved = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{t1_id}/escalate",
        headers=auth_headers(tok),
        json={"reason": "Should fail without reopen"},
    )
    assert esc_resolved.status_code == 409
    assert esc_resolved.json()["error"]["code"] == "ticket_resolved_requires_reopen"

    # Close ticket -> still rejected for escalation
    cls = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{t1_id}/close",
        headers=auth_headers(tok),
        json={"reason": "Closed"},
    )
    assert cls.status_code == 200
    esc_closed = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{t1_id}/escalate",
        headers=auth_headers(tok),
        json={"reason": "Should fail on closed"},
    )
    assert esc_closed.status_code == 409
    assert esc_closed.json()["error"]["code"] == "ticket_closed"

    # Because t1 is closed, a new active ticket t2 can acquire the conversation lock
    t2 = client.post(
        f"/api/v1/organizations/{org_id}/tickets",
        headers=auth_headers(tok),
        json={
            "subject": "Second Ticket",
            "description": "New active ticket",
            "conversation_id": conv_id,
        },
    )
    assert t2.status_code == 201

    # Reopening t1 while t2 holds active_conversation_lock MUST fail with 409 (NOT 500)
    reopen_conflict = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{t1_id}/reopen",
        headers=auth_headers(tok),
        json={"reason": "Conflicting reopen"},
    )
    assert reopen_conflict.status_code == 409
    assert reopen_conflict.json()["error"]["code"] == "active_conversation_ticket_conflict"
