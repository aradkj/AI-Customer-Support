"""PostgreSQL pgvector, multilingual FTS, hybrid retrieval, and FORCE RLS verification.

Runs against live ``pgvector/pgvector:pg16`` under non-superuser ``app_runtime`` role in CI.
Explicitly skipped on SQLite.
"""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.documents.models import Document, DocumentProcessingJob, DocumentVersion
from app.modules.knowledge.models import (
    ChunkEmbedding,
    CollectionDocument,
    DocumentChunk,
    KnowledgeCollection,
)
from tests.conftest import auth_headers, create_org, register_and_login

_IS_POSTGRES = os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql")


@pytest.mark.security
@pytest.mark.skipif(
    not _IS_POSTGRES,
    reason="Requires live pgvector/pgvector:pg16 PostgreSQL instance (runs in CI)",
)
def test_postgres_pgvector_fts_and_rls_on_all_phase2_tables(
    client: TestClient, db_session: Session
) -> None:
    alice = register_and_login(client, email="pgrag-alice@example.com")
    bob = register_and_login(client, email="pgrag-bob@example.com")
    alice_tok = str(alice["access_token"])
    bob_tok = str(bob["access_token"])

    org_a = create_org(client, token=alice_tok, name="PG RAG A", slug="pg-rag-a")
    org_b = create_org(client, token=bob_tok, name="PG RAG B", slug="pg-rag-b")
    org_a_id = str(org_a["id"])
    org_b_id = str(org_b["id"])

    col_a = client.post(
        f"/api/v1/organizations/{org_a_id}/collections",
        headers=auth_headers(alice_tok),
        json={"name": "PG Col A"},
    ).json()
    up_a = client.post(
        f"/api/v1/organizations/{org_a_id}/documents",
        headers=auth_headers(alice_tok),
        files={
            "file": (
                "pg-guide.md",
                b"# Refund Policy\n\nPostgreSQL pgvector supports full refund within 30 days.",
                "text/markdown",
            )
        },
    ).json()
    client.post(
        f"/api/v1/organizations/{org_a_id}/collections/{col_a['id']}/documents",
        headers=auth_headers(alice_tok),
        json={"document_id": up_a["document"]["id"]},
    )

    # Verify native pgvector column is populated and hybrid retrieval succeeds via server-side SQL
    apply_db_tenant_context(db_session, org_id=org_a_id, bypass_rls=False)
    vec_count = db_session.execute(
        text("SELECT count(*) FROM chunk_embeddings WHERE embedding_vec IS NOT NULL")
    ).scalar_one()
    assert vec_count >= 1
    db_session.rollback()

    ret_a = client.post(
        f"/api/v1/organizations/{org_a_id}/retrieval/query",
        headers=auth_headers(alice_tok),
        json={"query": "pgvector full refund 30 days", "collection_id": col_a["id"]},
    )
    assert ret_a.status_code == 200
    body_a = ret_a.json()
    assert body_a["semantic_candidate_count"] >= 1
    assert body_a["lexical_candidate_count"] >= 1
    assert body_a["items"][0]["retrieval_source"] == "both"

    # Under Org B context (or NO context), FORCE RLS must hide ALL 7 Phase 2 tables of Org A.
    for ctx_org in ("", org_b_id):
        apply_db_tenant_context(db_session, org_id=ctx_org, bypass_rls=False)
        for model in (
            Document,
            DocumentVersion,
            DocumentProcessingJob,
            KnowledgeCollection,
            CollectionDocument,
            DocumentChunk,
            ChunkEmbedding,
        ):
            assert db_session.execute(select(model)).scalars().all() == [], (
                f"RLS leak detected on {model.__tablename__} for ctx={ctx_org!r}"
            )
        db_session.rollback()
