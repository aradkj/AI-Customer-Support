"""Cross-tenant isolation and internal-note protection tests for Phase 4 agent."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.agent.models import ConversationMessage
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.security
def test_cross_tenant_conversation_isolation_and_internal_note_exclusion(
    client: TestClient, db_session: Session
) -> None:
    alice = register_and_login(client, email="agsec-alice@example.com")
    bob = register_and_login(client, email="agsec-bob@example.com")
    alice_tok = str(alice["access_token"])
    bob_tok = str(bob["access_token"])

    org_a = create_org(client, token=alice_tok, name="AgSec A", slug="agsec-a")
    org_b = create_org(client, token=bob_tok, name="AgSec B", slug="agsec-b")
    org_a_id = str(org_a["id"])
    org_b_id = str(org_b["id"])

    conv_b = client.post(
        f"/api/v1/organizations/{org_b_id}/conversations",
        headers=auth_headers(bob_tok),
        json={"subject": "Private B"},
    ).json()
    conv_b_id = str(conv_b["id"])

    # Add an internal-only operator note directly to Org B's conversation
    apply_db_tenant_context(db_session, org_id=org_b_id, bypass_rls=False)
    db_session.add(
        ConversationMessage(
            organization_id=org_b_id,
            conversation_id=conv_b_id,
            role="internal_note",
            content="CONFIDENTIAL INTERNAL NOTE - DO NOT SHOW CUSTOMER",
            is_internal=True,
        )
    )
    db_session.commit()

    # Bob's customer-visible messages endpoint MUST exclude internal_note
    msgs_b = client.get(
        f"/api/v1/organizations/{org_b_id}/conversations/{conv_b_id}/messages",
        headers=auth_headers(bob_tok),
    )
    assert msgs_b.status_code == 200
    assert all("CONFIDENTIAL INTERNAL NOTE" not in m["content"] for m in msgs_b.json())

    # Alice CANNOT read/message/inspect Org B's conversation
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/conversations/{conv_b_id}",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/conversations/{conv_b_id}",
            headers=auth_headers(alice_tok),
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_b_id}/conversations/{conv_b_id}/messages",
            headers=auth_headers(alice_tok),
            json={"message": "sneaky cross-tenant read"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/conversations/{conv_b_id}/executions",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
