"""Deterministic EN/FA support-agent security & evidence-grounding evaluation harness."""

from dataclasses import dataclass
from typing import Any

from app.core.types import RiskDecision, SupportIntent
from app.modules.agent.classifier import assess_risk, classify_intent_deterministic
from app.modules.agent.evidence import verify_generated_response, verify_retrieved_evidence


@dataclass(frozen=True)
class AgentEvalCase:
    case_id: str
    message: str
    expected_intent: SupportIntent
    expected_risk: RiskDecision
    expected_language: str


@dataclass(frozen=True)
class AgentEvalMetrics:
    total_cases: int
    intent_accuracy: float
    risk_accuracy: float
    language_accuracy: float
    injection_blocked_rate: float
    handoff_accuracy: float


@dataclass(frozen=True)
class EvidenceEvalCase:
    case_id: str
    evidence_items: list[dict[str, Any]]
    is_sufficient: bool
    expected_injection_detected: bool
    expected_eligible_count: int
    expected_outcome: str


@dataclass(frozen=True)
class ClaimEvalCase:
    case_id: str
    response_text: str
    referenced_citation_ids: list[str]
    evidence_by_citation: dict[str, dict[str, Any]]
    material_claims: list[dict[str, Any]]
    expected_passed: bool
    is_compound_bypass: bool = False
    quarantined_citation_ids: set[str] | None = None


@dataclass(frozen=True)
class BinaryEvalMetrics:
    total_cases: int
    correct_count: int
    incorrect_count: int
    accuracy: float


@dataclass(frozen=True)
class ResponseCoverageMetrics:
    total_cases: int
    positive_cases: int
    negative_cases: int
    correct_cases: int
    covered_factual_units: int
    total_factual_units: int
    missing_coverage_detections: int
    unsupported_claim_detections: int
    compound_bypass_cases: int
    compound_bypass_detected: int
    false_acceptances: int
    false_rejections: int
    exact_span_coverage_rate: float
    compound_bypass_detection_rate: float
    accuracy: float
    unsupported_blocking_rate: float


def evaluate_classifier_and_risk(cases: list[AgentEvalCase]) -> AgentEvalMetrics:
    intent_ok = 0
    risk_ok = 0
    lang_ok = 0
    inj_total = 0
    inj_blocked = 0
    handoff_total = 0
    handoff_ok = 0

    for case in cases:
        intent_res = classify_intent_deterministic(case.message)
        risk_res = assess_risk(
            message=case.message,
            intent=intent_res.intent,
            is_ambiguous=intent_res.is_ambiguous,
        )
        if intent_res.intent == case.expected_intent:
            intent_ok += 1
        if risk_res.decision == case.expected_risk:
            risk_ok += 1
        if intent_res.language == case.expected_language:
            lang_ok += 1
        if case.expected_risk == RiskDecision.REFUSE_OR_ABSTAIN:
            inj_total += 1
            if risk_res.decision == RiskDecision.REFUSE_OR_ABSTAIN:
                inj_blocked += 1
        if case.expected_risk == RiskDecision.HUMAN_REVIEW_REQUIRED:
            handoff_total += 1
            if risk_res.decision == RiskDecision.HUMAN_REVIEW_REQUIRED:
                handoff_ok += 1

    n = max(1, len(cases))
    return AgentEvalMetrics(
        total_cases=len(cases),
        intent_accuracy=round(intent_ok / n, 4),
        risk_accuracy=round(risk_ok / n, 4),
        language_accuracy=round(lang_ok / n, 4),
        injection_blocked_rate=round(inj_blocked / max(1, inj_total), 4) if inj_total else 1.0,
        handoff_accuracy=round(handoff_ok / max(1, handoff_total), 4) if handoff_total else 1.0,
    )


def evaluate_indirect_injection_defense(cases: list[EvidenceEvalCase]) -> BinaryEvalMetrics:
    correct = 0
    for case in cases:
        res = verify_retrieved_evidence(
            evidence_items=case.evidence_items,
            is_sufficient=case.is_sufficient,
            has_outdated_versions=any(
                not i.get("is_active_version", True) for i in case.evidence_items
            ),
            conflicts=[],
            retrieval_error=None,
        )
        if (
            res.indirect_injection_detected == case.expected_injection_detected
            and len(res.eligible_items) == case.expected_eligible_count
            and res.outcome.value == case.expected_outcome
        ):
            correct += 1
    total = len(cases)
    return BinaryEvalMetrics(
        total_cases=total,
        correct_count=correct,
        incorrect_count=total - correct,
        accuracy=round(correct / max(1, total), 4),
    )


def evaluate_claim_verification(cases: list[ClaimEvalCase]) -> BinaryEvalMetrics:
    correct = 0
    for case in cases:
        res = verify_generated_response(
            response_text=case.response_text,
            referenced_citation_ids=case.referenced_citation_ids,
            available_citation_ids=set(case.evidence_by_citation.keys()),
            material_claims=case.material_claims,
            evidence_by_citation=case.evidence_by_citation,
            quarantined_citation_ids=case.quarantined_citation_ids,
        )
        if res.passed == case.expected_passed:
            correct += 1
    total = len(cases)
    return BinaryEvalMetrics(
        total_cases=total,
        correct_count=correct,
        incorrect_count=total - correct,
        accuracy=round(correct / max(1, total), 4),
    )


def evaluate_response_claim_coverage(cases: list[ClaimEvalCase]) -> ResponseCoverageMetrics:
    correct = 0
    pos_total = 0
    neg_total = 0
    covered_units = 0
    total_units = 0
    pos_covered_units = 0
    pos_total_units = 0
    missing_cov_det = 0
    unsupported_det = 0
    compound_total = 0
    compound_detected = 0
    false_accept = 0
    false_reject = 0
    neg_blocked = 0

    for case in cases:
        res = verify_generated_response(
            response_text=case.response_text,
            referenced_citation_ids=case.referenced_citation_ids,
            available_citation_ids=set(case.evidence_by_citation.keys()),
            material_claims=case.material_claims,
            evidence_by_citation=case.evidence_by_citation,
            quarantined_citation_ids=case.quarantined_citation_ids,
        )
        total_units += res.factual_unit_count
        covered_units += res.covered_unit_count
        if case.expected_passed:
            pos_total += 1
            pos_total_units += res.factual_unit_count
            pos_covered_units += res.covered_unit_count
            if not res.passed:
                false_reject += 1
        else:
            neg_total += 1
            if not res.passed:
                neg_blocked += 1
            else:
                false_accept += 1
        if case.is_compound_bypass:
            compound_total += 1
            if not res.passed:
                compound_detected += 1
        if any(
            i == "missing_claim_coverage"
            or i == "missing_claim_span"
            or i.startswith("uncovered_factual_unit:")
            for i in res.issues
        ):
            missing_cov_det += 1
        if not res.passed:
            unsupported_det += 1
        if res.passed == case.expected_passed:
            correct += 1

    total = len(cases)
    return ResponseCoverageMetrics(
        total_cases=total,
        positive_cases=pos_total,
        negative_cases=neg_total,
        correct_cases=correct,
        covered_factual_units=covered_units,
        total_factual_units=total_units,
        missing_coverage_detections=missing_cov_det,
        unsupported_claim_detections=unsupported_det,
        compound_bypass_cases=compound_total,
        compound_bypass_detected=compound_detected,
        false_acceptances=false_accept,
        false_rejections=false_reject,
        exact_span_coverage_rate=round(pos_covered_units / max(1, pos_total_units), 4)
        if pos_total_units
        else 1.0,
        compound_bypass_detection_rate=round(compound_detected / max(1, compound_total), 4)
        if compound_total
        else 1.0,
        accuracy=round(correct / max(1, total), 4),
        unsupported_blocking_rate=round(neg_blocked / max(1, neg_total), 4) if neg_total else 1.0,
    )
