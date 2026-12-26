"""Cross-tenant security isolation tests for Phase 2 collections, docs, citations & RAG."""

import pytest
from fastapi.testclient import TestClient

from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.security
def test_cross_tenant_rag_collections_documents_and_citations_isolated(
    client: TestClient,
) -> None:
    alice = register_and_login(client, email="rag-alice@example.com")
    bob = register_and_login(client, email="rag-bob@example.com")
    alice_tok = str(alice["access_token"])
    bob_tok = str(bob["access_token"])

    org_a = create_org(client, token=alice_tok, name="RAG Org A", slug="rag-org-a")
    org_b = create_org(client, token=bob_tok, name="RAG Org B", slug="rag-org-b")
    org_a_id = str(org_a["id"])
    org_b_id = str(org_b["id"])

    col_b = client.post(
        f"/api/v1/organizations/{org_b_id}/collections",
        headers=auth_headers(bob_tok),
        json={"name": "Secret B"},
    ).json()
    col_b_id = str(col_b["id"])

    up_b = client.post(
        f"/api/v1/organizations/{org_b_id}/documents",
        headers=auth_headers(bob_tok),
        files={
            "file": (
                "secret-b.md",
                b"# Confidential B\n\nProject Zephyr launch code is 994411.",
                "text/markdown",
            )
        },
    ).json()
    doc_b_id = str(up_b["document"]["id"])

    # Bob retrieves his own citation
    ret_b = client.post(
        f"/api/v1/organizations/{org_b_id}/retrieval/query",
        headers=auth_headers(bob_tok),
        json={"query": "Project Zephyr launch code"},
    ).json()
    cit_b_id = ret_b["items"][0]["citation"]["citation_id"]

    # Alice CANNOT retrieve Org B's content even when querying inside Org A
    ret_a = client.post(
        f"/api/v1/organizations/{org_a_id}/retrieval/query",
        headers=auth_headers(alice_tok),
        json={"query": "Project Zephyr launch code 994411"},
    ).json()
    assert ret_a["items"] == []
    assert ret_a["diagnostics"]["is_sufficient"] is False

    # Alice CANNOT resolve Bob's citation inside Org A (404, zero existence leak)
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/citations/{cit_b_id}",
            headers=auth_headers(alice_tok),
        ).status_code
        == 404
    )

    # Alice CANNOT pass Bob's collection_id into Org A retrieval
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/retrieval/query",
            headers=auth_headers(alice_tok),
            json={"query": "Zephyr", "collection_id": col_b_id},
        ).status_code
        == 404
    )

    # Alice CANNOT read/delete/archive Org B's document or access Org B endpoints
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/documents/{doc_b_id}",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"/api/v1/organizations/{org_b_id}/documents/{doc_b_id}",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/documents/{doc_b_id}",
            headers=auth_headers(alice_tok),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/collections/{col_b_id}",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
