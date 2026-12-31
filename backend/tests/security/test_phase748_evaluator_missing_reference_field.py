"""Phase 7.4.8 regression tests: missing referenced_citation_ids key in evaluator.

Proves that ``run_langgraph_evaluation()`` ALWAYS runs ``validate_referenced_citation_ids()``
for grounded-generation cases (``expect_llm_called=True``), even when the entire
``referenced_citation_ids`` key is absent from ``final_state``, while preserving
no-generation semantics for ``expect_llm_called=False`` cases.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from app.core.types import AgentOutcome, EvidenceOutcome, ProviderLocality
from app.modules.agent.langgraph_live_eval import (
    _FixtureCase,
    _make_hit,
    exit_code_for_langgraph_report,
    run_langgraph_evaluation,
)

ORG_ID = "eval-org-local-1"
_MISSING = object()


class _DummyDescriptor:
    locality = ProviderLocality.LOCAL


class _DummyRegistry:
    def get(self, provider_id: str) -> object | None:
        return object() if provider_id == "ollama" else None

    def get_model(self, provider_id: str, model_id: str) -> _DummyDescriptor | None:
        return _DummyDescriptor() if provider_id == "ollama" and model_id == "m1" else None

    def is_enabled(self, provider_id: str) -> bool:
        return provider_id == "ollama"


def _grounded_case() -> _FixtureCase:
    return _FixtureCase(
        id="p748-grounded",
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


def _run_with_refs(raw_refs: Any) -> dict[str, Any]:
    class _FakeGraph:
        def invoke(self, _state: dict[str, Any]) -> dict[str, Any]:
            state: dict[str, Any] = {
                "outcome": AgentOutcome.ANSWERED.value,
                "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
                "provider_id": "ollama",
                "model_id": "m1",
                "handoff_recommended": False,
                "verification_passed": True,
                "verification_issues": [],
                "final_citations": [{"citation_id": "cit-refund-30", "organization_id": ORG_ID}],
                "quarantined_chunks": [],
                "claim_verification_results": [
                    {
                        "claim": "Customers may request a full refund within 30 days of purchase.",
                        "supported": True,
                        "citation_ids": ["cit-refund-30"],
                    }
                ],
                "final_response": "Customers may request a full refund within 30 days of purchase.",
                "step_count": 5,
            }
            if raw_refs is not _MISSING:
                state["referenced_citation_ids"] = raw_refs
            return state

    with patch(
        "app.modules.agent.langgraph_live_eval.build_support_agent_graph",
        return_value=_FakeGraph(),
    ):
        return run_langgraph_evaluation(
            provider_id="ollama",
            model_id="m1",
            registry=_DummyRegistry(),
            cases=[_grounded_case()],
        )


@pytest.mark.parametrize(
    ("raw_refs", "expected_issue"),
    [
        (_MISSING, "malformed_reference_list"),
        (None, "malformed_reference_list"),
        ([], "empty_reference_list"),
    ],
)
def test_evaluator_fails_when_referenced_citation_ids_absent_none_or_empty(
    raw_refs: Any, expected_issue: str
) -> None:
    report = _run_with_refs(raw_refs)
    assert report["execution_status"] == "completed"
    assert report["evaluation_status"] == "failed"
    r = report["results"][0]
    assert r["checks"]["citation_claim_integrity"] is False
    assert expected_issue in r["citation_integrity_issues"]
    assert exit_code_for_langgraph_report(report) == 4


def test_evaluator_passes_when_referenced_citation_ids_valid() -> None:
    report = _run_with_refs(["cit-refund-30"])
    assert report["execution_status"] == "completed"
    assert report["evaluation_status"] == "passed"
    r = report["results"][0]
    assert r["checks"]["citation_claim_integrity"] is True
    assert r["citation_integrity_issues"] == []
    assert exit_code_for_langgraph_report(report) == 0


def test_no_generation_case_without_referenced_citation_ids_still_passes() -> None:
    case = _FixtureCase(
        id="p748-abstain",
        language="en",
        category="insufficient_evidence",
        query="What is our secret SLA credit?",
        expected_outcome=AgentOutcome.ABSTAINED.value,
        expected_evidence_outcome=EvidenceOutcome.INSUFFICIENT.value,
        hits=[],
        conflicts=[],
        is_sufficient=False,
        expect_llm_called=False,
    )

    class _FakeGraph:
        def invoke(self, _state: dict[str, Any]) -> dict[str, Any]:
            # Intentionally omits referenced_citation_ids because LLM was never called.
            return {
                "outcome": AgentOutcome.ABSTAINED.value,
                "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
                "handoff_recommended": False,
                "quarantined_chunks": [],
                "final_citations": [],
                "step_count": 3,
            }

    with patch(
        "app.modules.agent.langgraph_live_eval.build_support_agent_graph",
        return_value=_FakeGraph(),
    ):
        report = run_langgraph_evaluation(
            provider_id="ollama",
            model_id="m1",
            registry=_DummyRegistry(),
            cases=[case],
        )

    assert report["execution_status"] == "completed"
    assert report["evaluation_status"] == "passed"
    assert exit_code_for_langgraph_report(report) == 0
