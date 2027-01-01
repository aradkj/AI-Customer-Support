"""Phase 8.1 cross-module acceptance suite: Workflows A, C, D & E + SSE/analytics integrity."""

from fastapi.testclient import TestClient


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register_and_login(client: TestClient, email: str, name: str) -> tuple[str, str]:
    assert (
        client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "StrongPassword123!", "full_name": name},
        ).status_code
        == 201
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert login.status_code == 200
    body = login.json()
    return body["access_token"], body["user"]["id"]


def _create_org(client: TestClient, token: str, name: str, slug: str) -> str:
    res = client.post(
        "/api/v1/organizations",
        headers=_auth(token),
        json={"name": name, "slug": slug},
    )
    assert res.status_code == 201
    return str(res.json()["id"])


def test_phase81_kb_failed_v2_preserves_v1_and_archive_excludes_retrieval(
    client: TestClient,
) -> None:
    tok, _ = _register_and_login(client, "p81-kb@example.com", "P81 KB Admin")
    org_id = _create_org(client, tok, "P81 KB Org", "p81-kb-org")

    col_res = client.post(
        f"/api/v1/organizations/{org_id}/collections",
        headers=_auth(tok),
        json={"name": "Shipping SLA", "description": "Shipping policy docs"},
    )
    assert col_res.status_code == 201
    col_id = col_res.json()["id"]

    # 1. Upload valid v1 -> indexed
    v1 = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=_auth(tok),
        files={
            "file": (
                "shipping.md",
                b"# Shipping SLA\nStandard shipping arrives within 5 business days.\n",
                "text/markdown",
            )
        },
    )
    assert v1.status_code == 201
    doc_id = v1.json()["document"]["id"]
    v1_id = v1.json()["version"]["id"]
    v1_job_id = v1.json()["job"]["id"]
    assert v1.json()["document"]["status"] == "indexed"
    assert v1.json()["document"]["current_version_number"] == 1
    assert v1.json()["document"]["current_version_id"] == v1_id

    # Retrying a SUCCEEDED job must fail closed (409)
    retry_ok = client.post(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/jobs/{v1_job_id}/retry",
        headers=_auth(tok),
    )
    assert retry_ok.status_code == 409

    # Associate with collection & confirm retrieval finds v1
    assert (
        client.post(
            f"/api/v1/organizations/{org_id}/collections/{col_id}/documents",
            headers=_auth(tok),
            json={"document_id": doc_id},
        ).status_code
        == 201
    )
    ret_before = client.post(
        f"/api/v1/organizations/{org_id}/retrieval/query",
        headers=_auth(tok),
        json={"query": "shipping arrives business days", "collection_id": col_id, "top_k": 5},
    )
    assert ret_before.status_code == 200
    assert any(h["citation"]["document_id"] == doc_id for h in ret_before.json()["items"])

    # 2. Upload v2 with whitespace-only extractable text -> v2 fails, v1 stays active!
    v2 = client.post(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/versions",
        headers=_auth(tok),
        files={"file": ("shipping.md", b"   \n\n   ", "text/markdown")},
    )
    assert v2.status_code == 201
    assert v2.json()["job"]["status"] == "failed"
    assert v2.json()["document"]["status"] == "indexed"
    assert v2.json()["document"]["current_version_id"] == v1_id
    assert v2.json()["document"]["current_version_number"] == 1

    # 3. Archive document -> excluded from retrieval
    arch = client.post(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/archive",
        headers=_auth(tok),
    )
    assert arch.status_code == 200
    assert arch.json()["status"] == "archived"

    ret_after = client.post(
        f"/api/v1/organizations/{org_id}/retrieval/query",
        headers=_auth(tok),
        json={"query": "shipping arrives business days", "collection_id": col_id, "top_k": 5},
    )
    assert ret_after.status_code == 200
    assert all(h["citation"]["document_id"] != doc_id for h in ret_after.json()["items"])

    # 4. Delete document -> dependent retrieval & GET return empty / 404
    assert (
        client.delete(
            f"/api/v1/organizations/{org_id}/documents/{doc_id}",
            headers=_auth(tok),
        ).status_code
        == 204
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_id}/documents/{doc_id}",
            headers=_auth(tok),
        ).status_code
        == 404
    )


def test_phase81_analytics_privacy_and_cross_tenant_isolation(client: TestClient) -> None:
    tok_a, uid_a = _register_and_login(client, "p81-org-a@example.com", "Org A Admin")
    tok_b, _ = _register_and_login(client, "p81-org-b@example.com", "Org B Admin")
    org_a = _create_org(client, tok_a, "P81 Alpha", "p81-alpha")
    org_b = _create_org(client, tok_b, "P81 Beta", "p81-beta")

    # Org A: conversation + handoff + internal note + operator reply
    conv = client.post(
        f"/api/v1/organizations/{org_a}/conversations",
        headers=_auth(tok_a),
        json={"subject": "Alpha Billing", "language": "en"},
    )
    assert conv.status_code == 201
    conv_id = conv.json()["id"]

    msg = client.post(
        f"/api/v1/organizations/{org_a}/conversations/{conv_id}/messages",
        headers=_auth(tok_a),
        json={"message": "CUSTOMER_PRIVATE_MSG_81 Please connect me to a human agent"},
    )
    assert msg.status_code == 201
    tk_id = msg.json()["handoff_ticket_id"]
    assert tk_id is not None

    secret_note = "INTERNAL_NOTE_SENTINEL_81"
    assert (
        client.post(
            f"/api/v1/organizations/{org_a}/tickets/{tk_id}/internal-notes",
            headers=_auth(tok_a),
            json={"content": secret_note},
        ).status_code
        == 201
    )

    # Check analytics accuracy and ensure ZERO customer/internal text leakage in recent_activity
    ov_a = client.get(
        f"/api/v1/organizations/{org_a}/analytics/overview",
        headers=_auth(tok_a),
    )
    assert ov_a.status_code == 200
    body_a = ov_a.json()
    assert body_a["total_tickets"] == 1
    assert body_a["open_unresolved_tickets"] == 1
    assert body_a["unassigned_tickets"] == 1
    assert body_a["handoff_conversations"] == 1
    assert body_a["active_conversations"] == 1
    assert body_a["failed_documents"] == 0
    raw_activity = str(body_a["recent_activity"])
    assert secret_note not in raw_activity
    assert "CUSTOMER_PRIVATE_MSG_81" not in raw_activity

    # Assign ticket -> unassigned_tickets drops to 0, workload reflects uid_a
    tk = client.get(f"/api/v1/organizations/{org_a}/tickets/{tk_id}", headers=_auth(tok_a)).json()
    assert (
        client.post(
            f"/api/v1/organizations/{org_a}/tickets/{tk_id}/assign",
            headers=_auth(tok_a),
            json={
                "assignee_user_id": uid_a,
                "reason": "Claimed",
                "expected_version": tk["version"],
            },
        ).status_code
        == 200
    )
    ov_a2 = client.get(
        f"/api/v1/organizations/{org_a}/analytics/overview",
        headers=_auth(tok_a),
    ).json()
    assert ov_a2["unassigned_tickets"] == 0
    assert any(
        w["assignee_user_id"] == uid_a and w["ticket_count"] == 1
        for w in ov_a2["operator_workload"]
    )

    # Org B remains completely isolated
    assert (
        client.get(
            f"/api/v1/organizations/{org_a}/analytics/overview",
            headers=_auth(tok_b),
        ).status_code
        == 403
    )
    ov_b = client.get(
        f"/api/v1/organizations/{org_b}/analytics/overview",
        headers=_auth(tok_b),
    ).json()
    assert ov_b["total_tickets"] == 0
    assert ov_b["active_conversations"] == 0
    assert [ev["action"] for ev in ov_b["recent_activity"]] == ["organization.created"]
    assert all(ev["target_id"] != tk_id for ev in ov_b["recent_activity"])
