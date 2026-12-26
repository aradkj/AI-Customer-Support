"""Deterministic EN/FA support-agent evaluation harness."""

from dataclasses import dataclass

from app.core.types import RiskDecision, SupportIntent
from app.modules.agent.classifier import assess_risk, classify_intent_deterministic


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
