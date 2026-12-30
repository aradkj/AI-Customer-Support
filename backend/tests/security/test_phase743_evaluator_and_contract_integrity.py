"""Phase 7.4.3 regression tests: evaluator status integrity & generation contract.

Covers:
1. Truthful (execution_status, evaluation_status) and CLI exit-code mapping (cases A-F),
   ensuring ``partial`` execution can NEVER report ``evaluation_status == "passed"``.
2. End-to-end ``run_langgraph_evaluation()`` behavior on partial errors, partial + quality
   failures (preserving failure details), all errors, blocked provider, and grounded
   generation requiring ``verification_passed is True``.
3. Strict ``parse_structured_output()`` and ``verify_generated_response()`` contract tests
   using real Phase 4.1.2 exact-span verification without mocking safety checks.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from app.core.types import AgentOutcome, EvidenceOutcome
from app.modules.agent.evidence import verify_generated_response
from app.modules.agent.generator import parse_structured_output
from app.modules.agent.langgraph_live_eval import (
    _FixtureCase,
    _make_hit,
    compute_eval_statuses,
    exit_code_for_langgraph_report,
    main,
    run_langgraph_evaluation,
)


def _base_evidence() -> dict[str, dict[str, Any]]:
    return {
        "cit-refund-30": {
            "citation_id": "cit-refund-30",
            "excerpt": "Customers may request a full refund within 30 days of purchase.",
            "is_active_version": True,
        },
        "cit-ship-5": {
            "citation_id": "cit-ship-5",
            "excerpt": "Standard shipping takes 5 business days.",
            "is_active_version": True,
        },
    }


def _fa_evidence() -> dict[str, dict[str, Any]]:
    return {
        "cit-fa-30": {
            "citation_id": "cit-fa-30",
            "excerpt": "مشتریان می‌توانند تا 30 روز پس از خرید درخواست بازپرداخت کامل دهند.",
            "is_active_version": True,
        }
    }


# ---------------------------------------------------------------------------
# 1. Evaluator status calculation & CLI exit-code integrity (Cases A-F)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exec_errors", "failed_count", "case_count", "expected_exec", "expected_eval", "expected_rc"),
    [
        # Case A: all executed, all quality passed
        (0, 0, 8, "completed", "passed", 0),
        # Case B: all executed, >=1 quality failed
        (0, 2, 8, "completed", "failed", 4),
        # Case C: partial execution, 0 quality failures -> NEVER "passed"
        (1, 0, 8, "partial", "inconclusive", 3),
        # Case D: partial execution, >=1 quality failure -> "failed", exit 3
        (1, 2, 8, "partial", "failed", 3),
        # Case E: all cases raised execution errors
        (8, 0, 8, "failed", "not_evaluated", 1),
        # Zero-case edge
        (0, 0, 0, "failed", "not_evaluated", 1),
    ],
)
def test_compute_eval_statuses_and_exit_codes(
    exec_errors: int,
    failed_count: int,
    case_count: int,
    expected_exec: str,
    expected_eval: str,
    expected_rc: int,
) -> None:
    exec_status, eval_status = compute_eval_statuses(
        exec_errors=exec_errors,
        failed_count=failed_count,
        case_count=case_count,
    )
    assert exec_status == expected_exec
    assert eval_status == expected_eval
    if exec_status == "partial":
        assert eval_status != "passed"
    assert (
        exit_code_for_langgraph_report(
            {"execution_status": exec_status, "evaluation_status": eval_status}
        )
        == expected_rc
    )


def test_case_f_blocked_provider_exit_code_2() -> None:
    report = {"execution_status": "blocked_no_live_provider", "evaluation_status": "not_evaluated"}
    assert exit_code_for_langgraph_report(report) == 2


class _FakeDescriptor:
    def __init__(self, locality: Any = None) -> None:
        from app.core.types import ProviderLocality

        self.locality = locality or ProviderLocality.LOCAL


class _FakeRegistry:
    def __init__(self, *, enabled: bool = True) -> None:
        self._enabled = enabled

    def get(self, provider_id: str) -> object | None:
        return object() if provider_id == "ollama" else None

    def get_model(self, provider_id: str, model_id: str) -> _FakeDescriptor | None:
        if provider_id == "ollama" and model_id == "qwen2.5:7b-instruct":
            return _FakeDescriptor()
        return None

    def is_enabled(self, provider_id: str) -> bool:
        return self._enabled and provider_id == "ollama"


class _FakeGraph:
    def __init__(self, behaviors: list[dict[str, Any] | Exception]) -> None:
        self._behaviors = list(behaviors)
        self._idx = 0

    def invoke(self, _state: dict[str, Any]) -> dict[str, Any]:
        item = self._behaviors[self._idx]
        self._idx += 1
        if isinstance(item, Exception):
            raise item
        return item


def _sample_case(
    case_id: str,
    *,
    expect_llm_called: bool = False,
    expected_outcome: str = AgentOutcome.ABSTAINED.value,
    expected_evidence_outcome: str = EvidenceOutcome.INSUFFICIENT.value,
) -> _FixtureCase:
    hits = (
        [
            _make_hit(
                citation_id="cit-refund-30",
                doc_id="refund-policy",
                content="Customers may request a full refund within 30 days of purchase.",
            )
        ]
        if expect_llm_called
        else []
    )
    return _FixtureCase(
        id=case_id,
        language="en",
        category="grounded_generation" if expect_llm_called else "insufficient_evidence",
        query="Test query?",
        expected_outcome=expected_outcome,
        expected_evidence_outcome=expected_evidence_outcome,
        hits=hits,
        conflicts=[],
        is_sufficient=expect_llm_called,
        expect_llm_called=expect_llm_called,
    )


def test_partial_execution_without_quality_failure_never_passes() -> None:
    cases = [_sample_case("c1"), _sample_case("c2")]
    fake_graph = _FakeGraph(
        [
            {
                "outcome": AgentOutcome.ABSTAINED.value,
                "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
                "handoff_recommended": False,
                "step_count": 3,
            },
            RuntimeError("simulated provider timeout"),
        ]
    )
    with patch(
        "app.modules.agent.langgraph_live_eval.build_support_agent_graph",
        return_value=fake_graph,
    ):
        report = run_langgraph_evaluation(
            provider_id="ollama",
            model_id="qwen2.5:7b-instruct",
            registry=_FakeRegistry(),
            cases=cases,
        )
    assert report["execution_status"] == "partial"
    assert report["evaluation_status"] == "inconclusive"
    assert report["evaluation_status"] != "passed"
    assert report["execution_error_count"] == 1
    assert report["quality_passed_count"] == 1
    assert report["quality_failed_count"] == 0
    assert exit_code_for_langgraph_report(report) == 3


def test_partial_execution_with_quality_failure_preserves_failure_details() -> None:
    cases = [_sample_case("c1"), _sample_case("c2")]
    fake_graph = _FakeGraph(
        [
            {
                "outcome": AgentOutcome.ANSWERED.value,  # Wrong outcome -> quality failure
                "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
                "handoff_recommended": False,
                "step_count": 3,
            },
            RuntimeError("simulated failure"),
        ]
    )
    with patch(
        "app.modules.agent.langgraph_live_eval.build_support_agent_graph",
        return_value=fake_graph,
    ):
        report = run_langgraph_evaluation(
            provider_id="ollama",
            model_id="qwen2.5:7b-instruct",
            registry=_FakeRegistry(),
            cases=cases,
        )
    assert report["execution_status"] == "partial"
    assert report["evaluation_status"] == "failed"
    assert report["execution_error_count"] == 1
    assert report["quality_failed_count"] == 1
    assert report["results"][0]["quality_status"] == "failed"
    assert report["results"][0]["checks"]["outcome_match"] is False
    assert report["results"][1]["status"] == "error"
    assert exit_code_for_langgraph_report(report) == 3


def test_grounded_case_requires_verification_passed_true() -> None:
    case = _sample_case(
        "grounded-1",
        expect_llm_called=True,
        expected_outcome=AgentOutcome.ANSWERED.value,
        expected_evidence_outcome=EvidenceOutcome.SUFFICIENT.value,
    )
    fake_graph = _FakeGraph(
        [
            {
                "outcome": AgentOutcome.ANSWERED.value,
                "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
                "provider_id": "ollama",
                "model_id": "qwen2.5:7b-instruct",
                "handoff_recommended": False,
                "verification_passed": False,
                "verification_issues": [],
                "final_citations": [{"citation_id": "cit-refund-30"}],
                "quarantined_chunks": [],
                "final_response": "Customers may request a full refund within 30 days of purchase.",
                "step_count": 5,
            }
        ]
    )
    with patch(
        "app.modules.agent.langgraph_live_eval.build_support_agent_graph",
        return_value=fake_graph,
    ):
        report = run_langgraph_evaluation(
            provider_id="ollama",
            model_id="qwen2.5:7b-instruct",
            registry=_FakeRegistry(),
            cases=[case],
        )
    assert report["execution_status"] == "completed"
    assert report["evaluation_status"] == "failed"
    assert report["results"][0]["checks"]["verification_passed"] is False
    assert exit_code_for_langgraph_report(report) == 4


def test_cli_main_returns_exit_code_2_when_provider_blocked() -> None:
    blocked = {
        "execution_status": "blocked_no_live_provider",
        "evaluation_status": "not_evaluated",
        "results": [],
    }
    with patch(
        "app.modules.agent.langgraph_live_eval.run_langgraph_evaluation",
        return_value=blocked,
    ):
        assert main(["--provider", "missing", "--model", "none"]) == 2


# ---------------------------------------------------------------------------
# 2. Strict parse_structured_output() & verify_generated_response() contract
# ---------------------------------------------------------------------------


def test_contract_valid_json_exact_span_passes() -> None:
    text = "Customers may request a full refund within 30 days of purchase."
    raw = json.dumps(
        {
            "response_text": text,
            "language": "en",
            "referenced_citation_ids": ["cit-refund-30"],
            "material_claims": [
                {
                    "claim": text,
                    "response_span": text,
                    "citation_ids": ["cit-refund-30"],
                }
            ],
            "handoff_recommended": False,
            "abstention_reason": None,
        }
    )
    parsed = parse_structured_output(raw)
    result = verify_generated_response(
        response_text=parsed.response_text,
        referenced_citation_ids=parsed.referenced_citation_ids,
        available_citation_ids={"cit-refund-30"},
        material_claims=[c.model_dump() for c in parsed.material_claims],
        evidence_by_citation=_base_evidence(),
    )
    assert result.passed is True
    assert result.issues == ()


@pytest.mark.parametrize(
    ("raw_payload", "expected_msg"),
    [
        ("not valid json {{{", "Invalid JSON"),
        # Missing required response_text
        (json.dumps({"language": "en"}), "schema validation"),
        # Missing required response_span inside material_claims
        (
            json.dumps(
                {
                    "response_text": "Full refund within 30 days of purchase.",
                    "referenced_citation_ids": ["cit-refund-30"],
                    "material_claims": [
                        {
                            "claim": "Full refund within 30 days of purchase.",
                            "citation_ids": ["cit-refund-30"],
                        }
                    ],
                }
            ),
            "schema validation",
        ),
        # Wrong field types
        (
            json.dumps(
                {
                    "response_text": "Full refund within 30 days of purchase.",
                    "referenced_citation_ids": "cit-refund-30",
                    "material_claims": {},
                }
            ),
            "schema validation",
        ),
    ],
)
def test_parse_structured_output_rejects_malformed_payloads(
    raw_payload: str, expected_msg: str
) -> None:
    with pytest.raises(ValueError, match=expected_msg):
        parse_structured_output(raw_payload)


def test_contract_claim_text_span_mismatch_fails() -> None:
    text = "Customers may request a full refund within 30 days of purchase."
    result = verify_generated_response(
        response_text=text,
        referenced_citation_ids=["cit-refund-30"],
        available_citation_ids={"cit-refund-30"},
        material_claims=[
            {
                "claim": "Refunds are permitted for 30 days.",
                "response_span": text,
                "citation_ids": ["cit-refund-30"],
            }
        ],
        evidence_by_citation=_base_evidence(),
    )
    assert result.passed is False
    assert "claim_text_span_mismatch" in result.issues


def test_contract_absent_response_span_fails() -> None:
    text = "Customers may request a full refund within 30 days of purchase."
    result = verify_generated_response(
        response_text=text,
        referenced_citation_ids=["cit-refund-30"],
        available_citation_ids={"cit-refund-30"},
        material_claims=[
            {
                "claim": "Refunds within 30 days.",
                "response_span": "Refunds within 30 days.",
                "citation_ids": ["cit-refund-30"],
            }
        ],
        evidence_by_citation=_base_evidence(),
    )
    assert result.passed is False
    assert "claim_span_not_in_response" in result.issues


def test_contract_unsupported_factual_unit_fails() -> None:
    sent_ok = "Customers may request a full refund within 30 days of purchase."
    sent_extra = "Free express overnight shipping is included for all orders."
    result = verify_generated_response(
        response_text=f"{sent_ok} {sent_extra}",
        referenced_citation_ids=["cit-refund-30"],
        available_citation_ids={"cit-refund-30"},
        material_claims=[
            {
                "claim": sent_ok,
                "response_span": sent_ok,
                "citation_ids": ["cit-refund-30"],
            }
        ],
        evidence_by_citation=_base_evidence(),
    )
    assert result.passed is False
    assert any(i.startswith("uncovered_factual_unit:") for i in result.issues)


def test_contract_missing_unknown_and_quarantined_citations_fail() -> None:
    text = "Customers may request a full refund within 30 days of purchase."
    # Missing citations
    res_missing = verify_generated_response(
        response_text=text,
        referenced_citation_ids=[],
        available_citation_ids={"cit-refund-30"},
        material_claims=[{"claim": text, "response_span": text, "citation_ids": []}],
        evidence_by_citation=_base_evidence(),
    )
    assert res_missing.passed is False
    assert "missing_citation_references" in res_missing.issues

    # Unknown / fabricated citation
    res_unknown = verify_generated_response(
        response_text=text,
        referenced_citation_ids=["cit-fake-999"],
        available_citation_ids={"cit-refund-30"},
        material_claims=[{"claim": text, "response_span": text, "citation_ids": ["cit-fake-999"]}],
        evidence_by_citation=_base_evidence(),
    )
    assert res_unknown.passed is False
    assert "fabricated_citation:cit-fake-999" in res_unknown.issues

    # Quarantined citation
    res_quarantined = verify_generated_response(
        response_text=text,
        referenced_citation_ids=["cit-refund-30"],
        available_citation_ids={"cit-refund-30"},
        material_claims=[{"claim": text, "response_span": text, "citation_ids": ["cit-refund-30"]}],
        evidence_by_citation=_base_evidence(),
        quarantined_citation_ids={"cit-refund-30"},
    )
    assert res_quarantined.passed is False
    assert "claim_cites_quarantined_evidence:cit-refund-30" in res_quarantined.issues


def test_contract_multiple_claims_exact_spans_pass() -> None:
    s1 = "Customers may request a full refund within 30 days of purchase."
    s2 = "Standard shipping takes 5 business days."
    result = verify_generated_response(
        response_text=f"{s1} {s2}",
        referenced_citation_ids=["cit-refund-30", "cit-ship-5"],
        available_citation_ids={"cit-refund-30", "cit-ship-5"},
        material_claims=[
            {"claim": s1, "response_span": s1, "citation_ids": ["cit-refund-30"]},
            {"claim": s2, "response_span": s2, "citation_ids": ["cit-ship-5"]},
        ],
        evidence_by_citation=_base_evidence(),
    )
    assert result.passed is True
    assert result.covered_unit_count == 2
    assert result.factual_unit_count == 2


def test_contract_persian_unicode_and_punctuation_exact_span() -> None:
    text = "مشتریان می‌توانند تا 30 روز پس از خرید درخواست بازپرداخت کامل دهند."
    res_ok = verify_generated_response(
        response_text=text,
        referenced_citation_ids=["cit-fa-30"],
        available_citation_ids={"cit-fa-30"},
        material_claims=[{"claim": text, "response_span": text, "citation_ids": ["cit-fa-30"]}],
        evidence_by_citation=_fa_evidence(),
    )
    assert res_ok.passed is True

    # Lead-in Persian clause unaccounted for -> fails closed
    res_bad = verify_generated_response(
        response_text=f"بله، ارسال رایگان هم داریم؛ {text}",
        referenced_citation_ids=["cit-fa-30"],
        available_citation_ids={"cit-fa-30"},
        material_claims=[{"claim": text, "response_span": text, "citation_ids": ["cit-fa-30"]}],
        evidence_by_citation=_fa_evidence(),
    )
    assert res_bad.passed is False
    assert any(i.startswith("uncovered_factual_unit:") for i in res_bad.issues)


def test_contract_leading_unaccounted_factual_clause_fails() -> None:
    lead = "Yes, we offer free shipping."
    body = "Customers may request a full refund within 30 days of purchase."
    result = verify_generated_response(
        response_text=f"{lead} {body}",
        referenced_citation_ids=["cit-refund-30"],
        available_citation_ids={"cit-refund-30"},
        material_claims=[
            {"claim": body, "response_span": body, "citation_ids": ["cit-refund-30"]},
        ],
        evidence_by_citation=_base_evidence(),
    )
    assert result.passed is False
    assert any(i.startswith("uncovered_factual_unit:") for i in result.issues)


def test_contract_empty_material_claims_with_factual_response_fails() -> None:
    text = "Customers may request a full refund within 30 days of purchase."
    result = verify_generated_response(
        response_text=text,
        referenced_citation_ids=["cit-refund-30"],
        available_citation_ids={"cit-refund-30"},
        material_claims=[],
        evidence_by_citation=_base_evidence(),
    )
    assert result.passed is False
    assert "missing_claim_coverage" in result.issues
