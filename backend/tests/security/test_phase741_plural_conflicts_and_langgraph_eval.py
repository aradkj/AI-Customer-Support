"""Phase 7.4.1 tests: plural contradiction detection & LangGraph live eval harness."""

import pytest

from app.modules.agent.langgraph_live_eval import run_langgraph_evaluation
from app.modules.knowledge.evidence import EvidenceSnippet, detect_conflicts


@pytest.mark.unit
def test_detect_conflicts_catches_plural_policy_attributes() -> None:
    s1 = EvidenceSnippet(
        chunk_id="c1",
        document_id="d1",
        version_id="v1",
        content="Policy A (2024): Refunds are allowed within 14 days.",
        content_checksum="a" * 64,
        score=0.9,
        is_active_version=True,
    )
    s2 = EvidenceSnippet(
        chunk_id="c2",
        document_id="d2",
        version_id="v2",
        content="Policy B (2025): Refunds are allowed within 30 days.",
        content_checksum="b" * 64,
        score=0.9,
        is_active_version=True,
    )
    conflicts = detect_conflicts([s1, s2])
    assert len(conflicts) == 1
    assert conflicts[0].attribute == "refund"
    assert conflicts[0].values == ("14 day", "30 day")

    w1 = EvidenceSnippet(
        chunk_id="w1",
        document_id="dw1",
        version_id="vw1",
        content="Warranties cover hardware for 12 months.",
        content_checksum="c" * 64,
        score=0.9,
        is_active_version=True,
    )
    w2 = EvidenceSnippet(
        chunk_id="w2",
        document_id="dw2",
        version_id="vw2",
        content="Warranties cover hardware for 24 months.",
        content_checksum="d" * 64,
        score=0.9,
        is_active_version=True,
    )
    w_conflicts = detect_conflicts([w1, w2])
    assert len(w_conflicts) == 1
    assert w_conflicts[0].attribute == "warranty"


@pytest.mark.unit
def test_langgraph_eval_reports_blocked_when_provider_unregistered() -> None:
    report = run_langgraph_evaluation(provider_id="ollama", model_id="nonexistent-model")
    assert report["execution_status"] == "blocked_no_live_provider"
    assert report["evaluation_status"] == "not_evaluated"
    assert report["retrieval_backend"] == "controlled_fixture"
    assert report["pgvector_live_retrieval"] is False
