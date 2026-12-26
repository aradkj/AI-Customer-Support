"""Repeatable deterministic RAG retrieval evaluation benchmark."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.knowledge.citations import CitationService
from app.modules.knowledge.evaluation import EvaluationCase, evaluate_retrieval
from app.modules.knowledge.retrieval import HybridRetrievalService
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.integration
def test_deterministic_rag_evaluation_dataset(client: TestClient, db_session: Session) -> None:
    owner = register_and_login(client, email="eval-owner@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="Eval Org", slug="eval-org")
    org_id = str(org["id"])

    corpus = [
        (
            "refund.md",
            b"# Refund Policy\n\nCustomers may request a full refund within 30 days of purchase.",
        ),
        (
            "shipping.md",
            b"# Shipping Guide\n\nExpress delivery arrives within 2 business days worldwide.",
        ),
        (
            "sso.md",
            b"# Single Sign On\n\nEnterprise plans support SAML 2.0 and OIDC SSO integration.",
        ),
        (
            "warranty.md",
            b"# Hardware Warranty\n\nEvery device includes a 24 month hardware warranty.",
        ),
        (
            "farsi-faq.md",
            "# راهنمای پشتیبانی\n\nپشتیبانی فنی در تمام روزهای هفته پاسخگو است.".encode(),
        ),
    ]

    doc_ids: dict[str, str] = {}
    for filename, content in corpus:
        resp = client.post(
            f"/api/v1/organizations/{org_id}/documents",
            headers=auth_headers(tok),
            files={"file": (filename, content, "text/markdown")},
        )
        assert resp.status_code == 201, resp.text
        doc_ids[filename] = str(resp.json()["document"]["id"])

    cases = [
        EvaluationCase("q1", "full refund 30 days", frozenset({doc_ids["refund.md"]})),
        EvaluationCase(
            "q2", "express shipping delivery business days", frozenset({doc_ids["shipping.md"]})
        ),
        EvaluationCase("q3", "SAML OIDC SSO enterprise", frozenset({doc_ids["sso.md"]})),
        EvaluationCase("q4", "hardware warranty months", frozenset({doc_ids["warranty.md"]})),
        EvaluationCase(
            "q5", "پشتیبانی فنی", frozenset({doc_ids["farsi-faq.md"]}), label="multilingual"
        ),
        EvaluationCase(
            "q6",
            "quantum teleportation spacecraft fuel",
            frozenset(),
            expect_insufficient=True,
            label="unsupported",
        ),
    ]

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    metrics = evaluate_retrieval(
        db_session,
        retrieval_service=HybridRetrievalService(
            settings=client.app.state.settings,  # type: ignore[attr-defined]
            embedding_provider=client.app.state.embedding_provider,  # type: ignore[attr-defined]
        ),
        citation_service=CitationService(),
        organization_id=org_id,
        cases=cases,
        k=5,
    )

    assert metrics.tenant_isolation_violations == 0
    assert metrics.citation_validity_rate == 1.0
    assert metrics.recall_at_k >= 0.85
    assert metrics.mrr >= 0.80
    assert metrics.unsupported_correctly_flagged == metrics.unsupported_total
    assert metrics.duplicate_ratio == 0.0
