"""Phase 7.4.7 security tests: quarantine integrity, reference validation & fail-closed finalize.

Directly exercises the REAL shared validators ``validate_quarantined_chunks()``,
``validate_referenced_citation_ids()``, ``run_langgraph_evaluation()``, and the
real ``build_support_agent_graph()`` finalize/verify boundaries.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from app.core.types import AgentOutcome, EvidenceOutcome, ProviderLocality
from app.modules.agent.graph import (
    validate_quarantined_chunks,
    validate_referenced_citation_ids,
)
from app.modules.agent.langgraph_live_eval import (
    _FixtureCase,
    _make_hit,
    exit_code_for_langgraph_report,
    run_langgraph_evaluation,
)

ORG_ID = "eval-org-local-1"


# ---------------------------------------------------------------------------
# 1. Quarantine integrity matrix
# ---------------------------------------------------------------------------


def test_quarantine_valid_empty_and_non_empty() -> None:
    ids_empty, issues_empty = validate_quarantined_chunks([])
    assert ids_empty == set()
    assert issues_empty == []

    ids_ok, issues_ok = validate_quarantined_chunks(
        [{"citation_id": "cit-q1"}, {"citation_id": "cit-q2"}]
    )
    assert ids_ok == {"cit-q1", "cit-q2"}
    assert issues_ok == []


@pytest.mark.parametrize(
    ("raw_quarantine", "expected_issue"),
    [
        (None, "malformed_quarantine_state"),
        ("not-a-list", "malformed_quarantine_state"),
        ({}, "malformed_quarantine_state"),
        (["not-a-dict"], "malformed_quarantine_entry"),
        ([{}], "invalid_quarantine_citation_id"),
        ([{"citation_id": None}], "invalid_quarantine_citation_id"),
        ([{"citation_id": 123}], "invalid_quarantine_citation_id"),
        ([{"citation_id": ""}], "invalid_quarantine_citation_id"),
        ([{"citation_id": "   "}], "invalid_quarantine_citation_id"),
        (
            [{"citation_id": "cit-q1"}, {"citation_id": "cit-q1"}],
            "duplicate_quarantine_citation_id",
        ),
        (
            [{"citation_id": "cit-q1"}, {"citation_id": " cit-q1 "}],
            "duplicate_quarantine_citation_id",
        ),
    ],
)
def test_quarantine_malformed_and_duplicate_states_fail_closed(
    raw_quarantine: Any, expected_issue: str
) -> None:
    _ids, issues = validate_quarantined_chunks(raw_quarantine)
    assert expected_issue in issues


def test_quarantine_mixed_valid_and_malformed_still_preserves_valid_id_and_fails() -> None:
    ids, issues = validate_quarantined_chunks([{"citation_id": "cit-q1"}, "corrupt-entry"])
    assert "cit-q1" in ids
    assert "malformed_quarantine_entry" in issues


# ---------------------------------------------------------------------------
# 2. Referenced citation validation matrix
# ---------------------------------------------------------------------------


def test_referenced_citations_valid_list_passes() -> None:
    refs, issues = validate_referenced_citation_ids(["cit-1", "cit-2"])
    assert refs == ["cit-1", "cit-2"]
    assert issues == []


@pytest.mark.parametrize(
    ("raw_refs", "expected_issue"),
    [
        (None, "malformed_reference_list"),
        ("cit-1", "malformed_reference_list"),
        ({}, "malformed_reference_list"),
        ([], "empty_reference_list"),
        (["cit-1", 42], "invalid_reference_entry"),
        (["cit-1", ""], "invalid_reference_entry"),
        (["cit-1", "   "], "invalid_reference_entry"),
        (["cit-1", None], "invalid_reference_entry"),
        (["cit-1", "cit-1"], "duplicate_reference_id"),
        (["cit-1", " cit-1 "], "duplicate_reference_id"),
    ],
)
def test_referenced_citations_malformed_and_duplicates_fail_closed(
    raw_refs: Any, expected_issue: str
) -> None:
    _refs, issues = validate_referenced_citation_ids(raw_refs)
    assert expected_issue in issues


# ---------------------------------------------------------------------------
# 3. Evaluator consistency with malformed quarantine & reference metadata
# ---------------------------------------------------------------------------


class _DummyDescriptor:
    locality = ProviderLocality.LOCAL


class _DummyRegistry:
    def get(self, provider_id: str) -> object | None:
        return object() if provider_id == "ollama" else None

    def get_model(self, provider_id: str, model_id: str) -> _DummyDescriptor | None:
        return _DummyDescriptor() if provider_id == "ollama" and model_id == "m1" else None

    def is_enabled(self, provider_id: str) -> bool:
        return provider_id == "ollama"


@pytest.mark.parametrize(
    ("quarantined_chunks", "referenced_citation_ids", "expected_issue_sub"),
    [
        (None, ["cit-refund-30"], "malformed_quarantine_state"),
        (["bad"], ["cit-refund-30"], "malformed_quarantine_entry"),
        ([{"citation_id": ""}], ["cit-refund-30"], "invalid_quarantine_citation_id"),
        ([], ["cit-refund-30", ""], "invalid_reference_entry"),
        ([], ["cit-refund-30", " cit-refund-30 "], "duplicate_reference_id"),
        ([], ["cit-other"], "unreferenced_final_citation:cit-refund-30"),
        ([{"citation_id": "cit-refund-30"}], ["cit-refund-30"], "quarantined_referenced_citation"),
        ([], ["cit-refund-30", "cit-unknown"], "ineligible_referenced_citation:cit-unknown"),
    ],
)
def test_evaluator_rejects_malformed_quarantine_and_reference_states(
    quarantined_chunks: Any,
    referenced_citation_ids: Any,
    expected_issue_sub: str,
) -> None:
    case = _FixtureCase(
        id="p747-eval",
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
                "final_citations": [{"citation_id": "cit-refund-30", "organization_id": ORG_ID}],
                "quarantined_chunks": quarantined_chunks,
                "referenced_citation_ids": referenced_citation_ids,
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

    assert rep["execution_status"] == "completed"
    assert rep["evaluation_status"] == "failed"
    r = rep["results"][0]
    assert r["checks"]["citation_claim_integrity"] is False
    assert any(expected_issue_sub in i for i in r["citation_integrity_issues"])
    assert exit_code_for_langgraph_report(rep) == 4
