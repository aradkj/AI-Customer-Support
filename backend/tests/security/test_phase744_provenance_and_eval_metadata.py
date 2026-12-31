"""Phase 7.4.4 deterministic regression tests for provenance, isolation & eval metadata.

Runs portably on both SQLite (local) and PostgreSQL 16 (CI).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.core.types import (
    AgentOutcome,
    DataTransferPolicy,
    EvidenceOutcome,
    ProviderLocality,
    RetrievalSource,
)
from app.modules.agent.evidence import verify_generated_response
from app.modules.agent.graph import build_support_agent_graph
from app.modules.agent.langgraph_live_eval import (
    _FixtureCase,
    _make_hit,
    run_langgraph_evaluation,
)
from app.modules.knowledge.citations import CitationReference
from app.modules.knowledge.evidence import assess_evidence
from app.modules.knowledge.retrieval import RetrievalHit, RetrievalResult
from app.modules.organizations.models import Organization
from app.modules.providers.models import OrganizationAIConfig
from app.modules.providers.router_service import ModelRouterService


class _DummyDescriptor:
    locality = ProviderLocality.LOCAL


class _DummyRegistry:
    def get(self, provider_id: str) -> object | None:
        return object() if provider_id == "ollama" else None

    def get_model(self, provider_id: str, model_id: str) -> _DummyDescriptor | None:
        return _DummyDescriptor() if provider_id == "ollama" and model_id == "m1" else None

    def is_enabled(self, provider_id: str) -> bool:
        return provider_id == "ollama"


class _CrossTenantRetrievalService:
    """Deliberately leaks a foreign-tenant hit to verify graph defense-in-depth."""

    def retrieve(self, _session: Any, *, organization_id: str, query: str, **_: Any) -> Any:
        foreign_hit = RetrievalHit(
            rank=1,
            citation=CitationReference(
                citation_id="cit:foreign:1",
                organization_id="org-FOREIGN-999",
                document_id="doc-foreign",
                version_id="v-foreign",
                version_number=1,
                chunk_id="c-foreign",
                display_name="secret.md",
                original_filename="secret.md",
                page_number=1,
                heading_path=(),
                content_checksum="f" * 64,
            ),
            content="Foreign tenant secret rebate is 99 percent.",
            retrieval_source=RetrievalSource.BOTH,
            semantic_score=0.95,
            lexical_score=0.95,
            fusion_score=0.95,
            rerank_score=0.95,
            is_active_version=True,
        )
        return RetrievalResult(
            query=query,
            items=(foreign_hit,),
            diagnostics=assess_evidence(
                raw_candidate_count=1,
                selected=[],
                min_score_threshold=0.1,
                duplicate_dropped_count=0,
            ),
            embedding_identity=None,
            reranker_name="rogue",
            semantic_candidate_count=1,
            lexical_candidate_count=0,
            latency_ms=0.1,
        )


class _FailingRetrievalService:
    def retrieve(self, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("simulated database connection failure")


def _make_local_graph_ctx() -> tuple[Any, Any, Organization, OrganizationAIConfig]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with factory() as session:
        org = Organization(
            id="org-trusted-a",
            name="Trusted A",
            slug="trusted-a",
            data_transfer_policy=DataTransferPolicy.LOCAL_ONLY.value,
        )
        cfg = OrganizationAIConfig(
            id="cfg-trusted-a",
            organization_id=org.id,
            preferred_chat_provider="ollama",
            preferred_chat_model="m1",
            preferred_embedding_provider="ollama",
            preferred_embedding_model="emb1",
            preferred_embedding_dimensions=32,
            allowed_providers_json=["ollama"],
            allowed_models_json=["m1"],
            prefer_local=True,
            fallback_enabled=False,
        )
        session.add(org)
        session.add(cfg)
        session.commit()
        session.refresh(org)
        session.refresh(cfg)
    return engine, factory, org, cfg


def test_graph_rejects_cross_tenant_hit_from_retrieval_service() -> None:
    engine, factory, org, cfg = _make_local_graph_ctx()
    try:
        with factory() as session:
            graph = build_support_agent_graph(
                session=session,
                organization=org,
                ai_config=cfg,
                retrieval_service=_CrossTenantRetrievalService(),  # type: ignore[arg-type]
                router_service=ModelRouterService(registry=_DummyRegistry()),  # type: ignore[arg-type]
            )
            final = graph.invoke(
                {
                    "organization_id": org.id,
                    "conversation_id": "c-x",
                    "customer_message_id": "m-x",
                    "request_id": "r-x",
                    "customer_message": "What is the enterprise rebate?",
                    "history": [],
                }
            )
            assert final["evidence_items"] == []
            assert final["final_citations"] == []
            assert final["outcome"] == AgentOutcome.ABSTAINED.value
    finally:
        engine.dispose()


def test_graph_fails_closed_on_retrieval_db_error() -> None:
    engine, factory, org, cfg = _make_local_graph_ctx()
    try:
        with factory() as session:
            graph = build_support_agent_graph(
                session=session,
                organization=org,
                ai_config=cfg,
                retrieval_service=_FailingRetrievalService(),  # type: ignore[arg-type]
                router_service=ModelRouterService(registry=_DummyRegistry()),  # type: ignore[arg-type]
            )
            final = graph.invoke(
                {
                    "organization_id": org.id,
                    "conversation_id": "c-db",
                    "customer_message_id": "m-db",
                    "request_id": "r-db",
                    "customer_message": "What is the refund policy?",
                    "history": [],
                }
            )
            assert final["outcome"] == AgentOutcome.HANDOFF_RECOMMENDED.value
            assert final["evidence_outcome"] == EvidenceOutcome.VERIFICATION_FAILED.value
            assert final["final_citations"] == []
    finally:
        engine.dispose()


def test_claim_cannot_borrow_support_from_unrelated_citation() -> None:
    text = "Customers may request a full refund within 30 days of purchase."
    result = verify_generated_response(
        response_text=text,
        referenced_citation_ids=["cit-refund", "cit-shipping"],
        available_citation_ids={"cit-refund", "cit-shipping"},
        material_claims=[
            {
                "claim": text,
                "response_span": text,
                # Points ONLY to shipping doc even though refund doc is in referenced set!
                "citation_ids": ["cit-shipping"],
            }
        ],
        evidence_by_citation={
            "cit-refund": {
                "citation_id": "cit-refund",
                "excerpt": "Customers may request a full refund within 30 days of purchase.",
                "is_active_version": True,
            },
            "cit-shipping": {
                "citation_id": "cit-shipping",
                "excerpt": "Standard shipping takes 5 business days.",
                "is_active_version": True,
            },
        },
    )
    assert result.passed is False
    assert any(not cr.supported for cr in result.claim_results)


def test_inactive_version_citation_fails_closed() -> None:
    text = "Customers may request a full refund within 30 days of purchase."
    result = verify_generated_response(
        response_text=text,
        referenced_citation_ids=["cit-old"],
        available_citation_ids={"cit-old"},
        material_claims=[{"claim": text, "response_span": text, "citation_ids": ["cit-old"]}],
        evidence_by_citation={
            "cit-old": {
                "citation_id": "cit-old",
                "excerpt": text,
                "is_active_version": False,
            }
        },
    )
    assert result.passed is False
    assert "claim_cites_outdated_version:cit-old" in result.issues


def test_eval_report_exposes_phase744_metadata_and_checks_citation_claim_integrity() -> None:
    case = _FixtureCase(
        id="meta-1",
        language="en",
        category="grounded_generation",
        query="Can I request a refund within 30 days?",
        expected_outcome=AgentOutcome.ANSWERED.value,
        expected_evidence_outcome=EvidenceOutcome.SUFFICIENT.value,
        hits=[
            _make_hit(
                citation_id="cit-refund-30",
                doc_id="refund-policy",
                content="Customers may request a full refund within 30 days of purchase.",
            )
        ],
        conflicts=[],
        is_sufficient=True,
        expect_llm_called=True,
    )

    class _FakeGraph:
        def invoke(self, _state: dict[str, Any]) -> dict[str, Any]:
            return {
                "outcome": AgentOutcome.ANSWERED.value,
                "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
                "provider_id": "ollama",
                "model_id": "m1",
                "handoff_recommended": False,
                "verification_passed": True,
                "verification_issues": [],
                "final_citations": [
                    {"citation_id": "cit-refund-30", "organization_id": "org-WRONG"}
                ],
                "quarantined_chunks": [],
                "claim_verification_results": [
                    {
                        "claim": "Customers may request a full refund within 30 days of purchase.",
                        "supported": True,
                        "citation_ids": ["cit-refund-30"],
                    }
                ],
                "final_response": "Customers may request a full refund within 30 days of purchase.",
                "step_timings_ms": {"retrieve": 1.2, "generate": 4.5, "verify": 0.4},
                "step_count": 5,
            }

    with patch(
        "app.modules.agent.langgraph_live_eval.build_support_agent_graph",
        return_value=_FakeGraph(),
    ):
        rep = run_langgraph_evaluation(
            provider_id="ollama",
            model_id="m1",
            registry=_DummyRegistry(),
            cases=[case],
        )

    assert rep["retrieval_backend"] == "controlled_fixture"
    assert rep["pgvector_live_retrieval"] is False
    assert rep["embedding_provider"] == "none_controlled_fixture"
    assert rep["embedding_model"] == "none_controlled_fixture"
    assert rep["retrieval_config"] == {"top_k": 5, "include_historical": False}
    assert rep["organization_isolation_status"] == "isolated_single_eval_org"
    r = rep["results"][0]
    assert r["eligible_citation_count"] == 1
    assert r["quarantined_citation_count"] == 0
    assert r["final_citation_count"] == 1
    assert r["verification_issue_count"] == 0
    assert r["step_timings_ms"]["retrieve"] == 1.2
    # Foreign organization_id in final_citations MUST fail citation_claim_integrity!
    assert r["checks"]["citation_claim_integrity"] is False
    assert rep["evaluation_status"] == "failed"
