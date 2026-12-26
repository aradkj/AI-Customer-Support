"""Integration tests for collections, documents, versioning, retrieval, citations, and cleanup."""

import pytest
from fastapi.testclient import TestClient

from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.integration
def test_full_document_lifecycle_versioning_retrieval_and_cleanup(client: TestClient) -> None:
    owner = register_and_login(client, email="rag-owner@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="RAG Corp", slug="rag-corp")
    org_id = str(org["id"])

    # 1. Create collection
    col_resp = client.post(
        f"/api/v1/organizations/{org_id}/collections",
        headers=auth_headers(tok),
        json={"name": "Support Policies", "description": "Customer-facing policies"},
    )
    assert col_resp.status_code == 201
    col_id = str(col_resp.json()["id"])

    # 2. Upload valid Markdown document
    up = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=auth_headers(tok),
        files={
            "file": (
                "refund-policy.md",
                (
                    b"# Refund Policy\n\n"
                    b"Customers may request a full refund within 30 days of purchase."
                ),
                "text/markdown",
            )
        },
    )
    assert up.status_code == 201, up.text
    doc_data = up.json()
    doc_id = str(doc_data["document"]["id"])
    v1_id = str(doc_data["version"]["id"])
    assert doc_data["document"]["status"] == "indexed"
    assert doc_data["version"]["chunk_count"] >= 1
    assert doc_data["job"]["status"] == "succeeded"
    # Never expose local storage paths in API responses
    assert "storage_key" not in doc_data["document"]

    # 3. Associate with collection
    assoc = client.post(
        f"/api/v1/organizations/{org_id}/collections/{col_id}/documents",
        headers=auth_headers(tok),
        json={"document_id": doc_id},
    )
    assert assoc.status_code == 201

    # 4. Hybrid retrieval scoped to collection
    ret = client.post(
        f"/api/v1/organizations/{org_id}/retrieval/query",
        headers=auth_headers(tok),
        json={"query": "full refund 30 days", "collection_id": col_id, "top_k": 5},
    )
    assert ret.status_code == 200, ret.text
    body = ret.json()
    assert body["diagnostics"]["is_sufficient"] is True
    assert len(body["items"]) >= 1
    first = body["items"][0]
    assert first["citation"]["document_id"] == doc_id
    assert first["citation"]["version_id"] == v1_id
    assert first["citation"]["version_number"] == 1
    assert first["is_active_version"] is True

    # 5. Citation resolution verifies provenance
    cit_id = first["citation"]["citation_id"]
    resolved = client.get(
        f"/api/v1/organizations/{org_id}/citations/{cit_id}",
        headers=auth_headers(tok),
    )
    assert resolved.status_code == 200
    assert "refund" in resolved.json()["content"].lower()

    # 6. Upload a BROKEN v2 PDF -> processing fails, MUST preserve valid indexed v1!
    bad_v2 = client.post(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/versions",
        headers=auth_headers(tok),
        files={"file": ("broken.pdf", b"%PDF-1.4\ncorrupted", "application/pdf")},
    )
    assert bad_v2.status_code == 201
    assert bad_v2.json()["job"]["status"] == "failed"
    assert bad_v2.json()["document"]["status"] == "indexed"
    assert bad_v2.json()["document"]["current_version_id"] == v1_id

    # 7. Archive excludes document from normal retrieval
    arch = client.post(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}/archive",
        headers=auth_headers(tok),
    )
    assert arch.status_code == 200
    assert arch.json()["status"] == "archived"

    after_arch = client.post(
        f"/api/v1/organizations/{org_id}/retrieval/query",
        headers=auth_headers(tok),
        json={"query": "full refund 30 days", "collection_id": col_id},
    ).json()
    assert after_arch["items"] == []
    assert after_arch["diagnostics"]["is_sufficient"] is False

    # 8. Permanent delete removes DB records and returns 204
    deleted = client.delete(
        f"/api/v1/organizations/{org_id}/documents/{doc_id}",
        headers=auth_headers(tok),
    )
    assert deleted.status_code == 204
    assert (
        client.get(
            f"/api/v1/organizations/{org_id}/documents/{doc_id}",
            headers=auth_headers(tok),
        ).status_code
        == 404
    )
