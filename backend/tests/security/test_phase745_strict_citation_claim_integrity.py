"""Phase 7.4.5 regression matrix: strict citation-to-claim & mandatory org provenance.

Exercises the REAL ``validate_citation_claim_integrity()`` helper, the real
``run_langgraph_evaluation()`` runner, and the real ``build_support_agent_graph()``
nodes (with zero default-value ``organization_id`` fallbacks).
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
    validate_citation_claim_integrity,
)

ORG_ID = "eval-org-local-1"


def _cit(cid: str = "cit-1", org_id: Any = ORG_ID, *, include_org: bool = True) -> dict[str, Any]:
    d: dict[str, Any] = {"citation_id": cid}
    if include_org:
        d["organization_id"] = org_id
    return d


def _claim(
    text: str = "Customers may request a full refund within 30 days.",
    *,
    cids: Any = None,
    supported: Any = True,
) -> dict[str, Any]:
    return {
        "claim": text,
        "supported": supported,
        "citation_ids": ["cit-1"] if cids is None else cids,
    }


# ---------------------------------------------------------------------------
# A. Claim verification matrix
# ---------------------------------------------------------------------------


def test_empty_and_missing_claim_verification_results_fail() -> None:
    for bad in (None, [], "not-a-list"):
        ok, issues = validate_citation_claim_integrity(
            final_citations=[_cit("cit-1")],
            claim_verification_results=bad,
            eligible_citation_ids={"cit-1"},
            quarantined_citation_ids=set(),
            trusted_org_id=ORG_ID,
        )
        assert ok is False
        assert "missing_or_empty_claim_verification_results" in issues


def test_only_unsupported_claims_fail_and_do_not_cover_citations() -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[_cit("cit-1")],
        claim_verification_results=[_claim(supported=False, cids=["cit-1"])],
        eligible_citation_ids={"cit-1"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_ID,
    )
    assert ok is False
    assert "no_supported_claims" in issues
    assert "final_citation_unbacked_by_supported_claim:cit-1" in issues


def test_supported_claim_with_no_citation_fails() -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[_cit("cit-1")],
        claim_verification_results=[_claim(supported=True, cids=[])],
        eligible_citation_ids={"cit-1"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_ID,
    )
    assert ok is False
    assert "supported_claim_missing_citations" in issues


def test_two_claims_with_different_valid_citations_pass() -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[_cit("cit-refund"), _cit("cit-ship")],
        claim_verification_results=[
            _claim("Refunds within 30 days.", cids=["cit-refund"]),
            _claim("Shipping takes 5 days.", cids=["cit-ship"]),
        ],
        eligible_citation_ids={"cit-refund", "cit-ship"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_ID,
    )
    assert ok is True
    assert issues == ()


def test_final_citation_unbacked_by_any_supported_claim_fails() -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[_cit("cit-refund"), _cit("cit-extra")],
        claim_verification_results=[
            _claim("Refunds within 30 days.", cids=["cit-refund"]),
        ],
        eligible_citation_ids={"cit-refund", "cit-extra"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_ID,
    )
    assert ok is False
    assert "final_citation_unbacked_by_supported_claim:cit-extra" in issues


def test_duplicate_claim_verification_records_fail() -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[_cit("cit-1")],
        claim_verification_results=[
            _claim("Refunds within 30 days.", cids=["cit-1"]),
            _claim("refunds within 30 days.", cids=["cit-1"]),
        ],
        eligible_citation_ids={"cit-1"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_ID,
    )
    assert ok is False
    assert "duplicate_claim_verification_record" in issues


def test_malformed_claim_verification_records_fail() -> None:
    for bad_record in (
        "bad-string",
        {"claim": "", "supported": True, "citation_ids": ["cit-1"]},
        {"claim": "Valid claim", "supported": "yes", "citation_ids": ["cit-1"]},
        {"claim": "Valid claim", "supported": True, "citation_ids": "cit-1"},
        {"claim": "Valid claim", "supported": True, "citation_ids": [""]},
    ):
        ok, issues = validate_citation_claim_integrity(
            final_citations=[_cit("cit-1")],
            claim_verification_results=[bad_record],
            eligible_citation_ids={"cit-1"},
            quarantined_citation_ids=set(),
            trusted_org_id=ORG_ID,
        )
        assert ok is False
        assert len(issues) >= 1


# ---------------------------------------------------------------------------
# B. Organization provenance matrix (NO default-value fallback!)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("citation", "expected_issue_prefix"),
    [
        (_cit("cit-1", include_org=False), "missing_citation_organization_id:cit-1"),
        (_cit("cit-1", org_id=None), "missing_citation_organization_id:cit-1"),
        (_cit("cit-1", org_id=""), "empty_or_invalid_citation_organization_id:cit-1"),
        (_cit("cit-1", org_id="   "), "empty_or_invalid_citation_organization_id:cit-1"),
        (_cit("cit-1", org_id="org-FOREIGN"), "foreign_citation_organization_id:cit-1"),
        ("malformed-entry", "malformed_final_citation_entry"),
        ({"organization_id": ORG_ID}, "missing_final_citation_id"),
    ],
)
def test_mandatory_organization_provenance_fails_closed(
    citation: Any, expected_issue_prefix: str
) -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[citation],
        claim_verification_results=[_claim()],
        eligible_citation_ids={"cit-1"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_ID,
    )
    assert ok is False
    assert expected_issue_prefix in issues


# ---------------------------------------------------------------------------
# C. Citation eligibility matrix
# ---------------------------------------------------------------------------


def test_unknown_and_quarantined_citations_fail() -> None:
    ok_unk, issues_unk = validate_citation_claim_integrity(
        final_citations=[_cit("cit-unknown")],
        claim_verification_results=[_claim(cids=["cit-unknown"])],
        eligible_citation_ids={"cit-1"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_ID,
    )
    assert ok_unk is False
    assert "ineligible_final_citation:cit-unknown" in issues_unk

    ok_q, issues_q = validate_citation_claim_integrity(
        final_citations=[_cit("cit-evil")],
        claim_verification_results=[_claim(cids=["cit-evil"])],
        eligible_citation_ids={"cit-evil"},
        quarantined_citation_ids={"cit-evil"},
        trusted_org_id=ORG_ID,
    )
    assert ok_q is False
    assert "quarantined_final_citation:cit-evil" in issues_q


# ---------------------------------------------------------------------------
# D. Evaluator integration: missing claim or org metadata cannot pass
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
    ("final_citations", "claim_results"),
    [
        # Missing claim_verification_results
        ([{"citation_id": "cit-refund-30", "organization_id": ORG_ID}], None),
        # Empty claim_verification_results
        ([{"citation_id": "cit-refund-30", "organization_id": ORG_ID}], []),
        # Missing organization_id on final citation
        (
            [{"citation_id": "cit-refund-30"}],
            [
                {
                    "claim": "Refund within 30 days.",
                    "supported": True,
                    "citation_ids": ["cit-refund-30"],
                }
            ],
        ),
        # Null organization_id on final citation
        (
            [{"citation_id": "cit-refund-30", "organization_id": None}],
            [
                {
                    "claim": "Refund within 30 days.",
                    "supported": True,
                    "citation_ids": ["cit-refund-30"],
                }
            ],
        ),
        # Malformed non-dict final citation entry (must fail quality, NOT crash!)
        (
            ["not-a-dict"],
            [
                {
                    "claim": "Refund within 30 days.",
                    "supported": True,
                    "citation_ids": ["cit-refund-30"],
                }
            ],
        ),
    ],
)
def test_evaluator_fails_quality_on_missing_claim_or_org_metadata(
    final_citations: list[Any], claim_results: Any
) -> None:
    case = _FixtureCase(
        id="p745-eval-1",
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
            state: dict[str, Any] = {
                "outcome": AgentOutcome.ANSWERED.value,
                "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
                "provider_id": "ollama",
                "model_id": "m1",
                "handoff_recommended": False,
                "verification_passed": True,
                "verification_issues": [],
                "final_citations": final_citations,
                "quarantined_chunks": [],
                "final_response": "Customers may request a full refund within 30 days of purchase.",
                "step_count": 5,
            }
            if claim_results is not None:
                state["claim_verification_results"] = claim_results
            return state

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
    assert rep["results"][0]["checks"]["citation_claim_integrity"] is False
    assert len(rep["results"][0]["citation_integrity_issues"]) >= 1
    assert exit_code_for_langgraph_report(rep) == 4
