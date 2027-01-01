"""Phase 8 end-to-end product workflow tests: conversations, tickets, KB, analytics & isolation."""

from fastapi.testclient import TestClient


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register_and_login(client: TestClient, email: str, name: str) -> tuple[str, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!", "full_name": name},
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert login.status_code == 200, login.text
    data = login.json()
    return data["access_token"], data["user"]["id"]


def _create_org(client: TestClient, token: str, name: str, slug: str) -> str:
    res = client.post(
        "/api/v1/organizations",
        headers=_auth_header(token),
        json={"name": name, "slug": slug},
    )
    assert res.status_code == 201, res.text
    return str(res.json()["id"])


def test_phase8_full_support_ticket_conversation_and_analytics_lifecycle(
    client: TestClient,
) -> None:
    admin_tok, admin_uid = _register_and_login(client, "p8-admin@example.com", "P8 Admin")
    other_tok, _ = _register_and_login(client, "p8-other@example.com", "P8 Other")
    org_a = _create_org(client, admin_tok, "P8 Org A", "p8-org-a")
    org_b = _create_org(client, other_tok, "P8 Org B", "p8-org-b")

    # 1. Customer creates conversation and requests human handoff
    conv_res = client.post(
        f"/api/v1/organizations/{org_a}/conversations",
        headers=_auth_header(admin_tok),
        json={"subject": "Need human support", "language": "en"},
    )
    assert conv_res.status_code == 201, conv_res.text
    conv_id = conv_res.json()["id"]

    msg_res = client.post(
        f"/api/v1/organizations/{org_a}/conversations/{conv_id}/messages",
        headers=_auth_header(admin_tok),
        json={"message": "Please let me speak to a human agent immediately"},
    )
    assert msg_res.status_code == 201, msg_res.text
    send_body = msg_res.json()
    ticket_id = send_body["handoff_ticket_id"]
    assert ticket_id is not None
    assert send_body["handoff_ticket_created"] is True

    # 2. Operator inspects queue with unassigned filter
    q_res = client.get(
        f"/api/v1/organizations/{org_a}/tickets?unassigned=true",
        headers=_auth_header(admin_tok),
    )
    assert q_res.status_code == 200
    assert any(t["id"] == ticket_id for t in q_res.json()["items"])

    # 3. Assign, update priority, escalate, reply & internal note
    tk = client.get(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}",
        headers=_auth_header(admin_tok),
    ).json()
    assigned = client.post(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/assign",
        headers=_auth_header(admin_tok),
        json={
            "assignee_user_id": admin_uid,
            "reason": "Taking ownership",
            "expected_version": tk["version"],
        },
    )
    assert assigned.status_code == 200, assigned.text
    v = assigned.json()["version"]

    prio = client.patch(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/priority",
        headers=_auth_header(admin_tok),
        json={"priority": "urgent", "reason": "SLA impact", "expected_version": v},
    )
    assert prio.status_code == 200, prio.text
    assert prio.json()["priority"] == "urgent"
    v = prio.json()["version"]

    esc = client.post(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/escalate",
        headers=_auth_header(admin_tok),
        json={"reason": "Tier 2 review", "new_priority": "urgent", "expected_version": v},
    )
    assert esc.status_code == 200, esc.text
    v = esc.json()["version"]

    note = client.post(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/internal-notes",
        headers=_auth_header(admin_tok),
        json={"content": "TOP_SECRET_INTERNAL_NOTE"},
    )
    assert note.status_code == 201
    reply = client.post(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/reply",
        headers=_auth_header(admin_tok),
        json={"content": "We are reviewing your account now."},
    )
    assert reply.status_code == 201

    # Customer-visible messages NEVER contain internal notes
    vis_msgs = client.get(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/messages",
        headers=_auth_header(admin_tok),
    )
    assert vis_msgs.status_code == 200
    assert all("TOP_SECRET_INTERNAL_NOTE" not in m["content"] for m in vis_msgs.json())

    # Full operator history contains messages, assignments, escalations
    hist = client.get(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/history",
        headers=_auth_header(admin_tok),
    ).json()
    assert len(hist["assignments"]) >= 1
    assert len(hist["escalations"]) >= 1

    # 4. Resolve -> Close -> Reject invalid transition -> Reopen
    resolved = client.post(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/resolve",
        headers=_auth_header(admin_tok),
        json={"reason": "Resolved", "expected_version": v},
    )
    assert resolved.status_code == 200, resolved.text
    v = resolved.json()["version"]

    closed = client.post(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/close",
        headers=_auth_header(admin_tok),
        json={"reason": "Closed", "expected_version": v},
    )
    assert closed.status_code == 200, closed.text
    v = closed.json()["version"]

    bad_transition = client.post(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/status",
        headers=_auth_header(admin_tok),
        json={"status": "in_progress", "reason": "Invalid jump", "expected_version": v},
    )
    assert bad_transition.status_code == 409

    reopened = client.post(
        f"/api/v1/organizations/{org_a}/tickets/{ticket_id}/reopen",
        headers=_auth_header(admin_tok),
        json={"reason": "Follow-up needed", "expected_version": v},
    )
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "open"

    # 5. Conversation close & reopen lifecycle
    c_closed = client.post(
        f"/api/v1/organizations/{org_a}/conversations/{conv_id}/close",
        headers=_auth_header(admin_tok),
    )
    assert c_closed.status_code == 200
    assert c_closed.json()["status"] == "closed"

    c_reopen = client.post(
        f"/api/v1/organizations/{org_a}/conversations/{conv_id}/reopen",
        headers=_auth_header(admin_tok),
    )
    assert c_reopen.status_code == 200
    assert c_reopen.json()["status"] == "open"

    # 6. Cross-tenant isolation: Org B cannot access Org A conversation, ticket, or analytics
    assert (
        client.post(
            f"/api/v1/organizations/{org_a}/conversations/{conv_id}/close",
            headers=_auth_header(other_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b}/tickets/{ticket_id}",
            headers=_auth_header(other_tok),
        ).status_code
        == 404
    )

    # 7. Extended analytics overview reports real SQL-aggregated counts
    ov_a = client.get(
        f"/api/v1/organizations/{org_a}/analytics/overview",
        headers=_auth_header(admin_tok),
    )
    assert ov_a.status_code == 200, ov_a.text
    body_a = ov_a.json()
    assert body_a["total_tickets"] >= 1
    assert body_a["total_escalations"] >= 1
    assert body_a["active_conversations"] >= 1
    assert "unassigned_tickets" in body_a
    assert "handoff_conversations" in body_a
    assert "failed_documents" in body_a
    assert len(body_a["recent_activity"]) >= 1

    ov_b = client.get(
        f"/api/v1/organizations/{org_b}/analytics/overview",
        headers=_auth_header(other_tok),
    ).json()
    assert ov_b["total_tickets"] == 0
    assert ov_b["active_conversations"] == 0


def test_phase8_knowledge_collection_and_document_lifecycle(client: TestClient) -> None:
    admin_tok, _ = _register_and_login(client, "p8-kb@example.com", "P8 KB Admin")
    org_id = _create_org(client, admin_tok, "P8 KB Org", "p8-kb-org")

    col = client.post(
        f"/api/v1/organizations/{org_id}/collections",
        headers=_auth_header(admin_tok),
        json={"name": "Refund Policies", "description": "Customer refund docs"},
    )
    assert col.status_code == 201, col.text
    col_id = col.json()["id"]

    upload = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=_auth_header(admin_tok),
        files={"file": ("refund.md", b"# Refunds\nCustomers have 30 days.", "text/markdown")},
    )
    assert upload.status_code == 201, upload.text
    up_json = upload.json()
    doc_id = up_json["document"]["id"]
    assert up_json["document"]["current_version_number"] == 1

    # Associate document with collection & verify listing
    assoc = client.post(
        f"/api/v1/organizations/{org_id}/collections/{col_id}/documents",
        headers=_auth_header(admin_tok),
        json={"document_id": doc_id},
    )
    assert assoc.status_code == 201
    col_docs = client.get(
        f"/api/v1/organizations/{org_id}/collections/{col_id}/documents",
        headers=_auth_header(admin_tok),
    )
    assert col_docs.status_code == 200
    assert any(d["id"] == doc_id for d in col_docs.json())

    # Upload v2 & verify versions/jobs
    v2 = client.post(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/versions",
        headers=_auth_header(admin_tok),
        files={"file": ("refund.md", b"# Refunds\nCustomers have 45 days.", "text/markdown")},
    )
    assert v2.status_code == 201, v2.text
    versions = client.get(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/versions",
        headers=_auth_header(admin_tok),
    ).json()
    assert len(versions) == 2

    jobs = client.get(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/jobs",
        headers=_auth_header(admin_tok),
    ).json()
    assert len(jobs) == 2

    # Archive & delete document
    arch = client.post(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/archive",
        headers=_auth_header(admin_tok),
    )
    assert arch.status_code == 200
    assert arch.json()["status"] == "archived"

    deleted = client.delete(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}",
        headers=_auth_header(admin_tok),
    )
    assert deleted.status_code == 204
    assert (
        client.get(
            f"/api/v1/organizations/{org_id}/documents/{doc_id}",
            headers=_auth_header(admin_tok),
        ).status_code
        == 404
    )

    # Archive collection
    col_arch = client.post(
        f"/api/v1/organizations/{org_id}/collections/{col_id}/archive",
        headers=_auth_header(admin_tok),
    )
    assert col_arch.status_code == 200
    assert col_arch.json()["status"] == "archived"
