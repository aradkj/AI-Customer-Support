"""Unit tests for ticket lifecycle transition matrix, categories & handoff reason mapping."""

import pytest

from app.core.errors import ValidationAppError
from app.core.types import HandoffReason, TicketStatus
from app.modules.tickets.evaluation import TransitionEvalCase, evaluate_transition_matrix
from app.modules.tickets.service import map_agent_outcome_to_handoff_reason, normalize_category


@pytest.mark.unit
def test_ticket_transition_matrix_evaluation() -> None:
    cases = [
        TransitionEvalCase(TicketStatus.OPEN, TicketStatus.ASSIGNED, True),
        TransitionEvalCase(TicketStatus.OPEN, TicketStatus.RESOLVED, True),
        TransitionEvalCase(TicketStatus.ASSIGNED, TicketStatus.IN_PROGRESS, True),
        TransitionEvalCase(TicketStatus.IN_PROGRESS, TicketStatus.WAITING_FOR_CUSTOMER, True),
        TransitionEvalCase(
            TicketStatus.WAITING_FOR_CUSTOMER, TicketStatus.WAITING_FOR_INTERNAL_REVIEW, True
        ),
        TransitionEvalCase(TicketStatus.WAITING_FOR_INTERNAL_REVIEW, TicketStatus.RESOLVED, True),
        TransitionEvalCase(TicketStatus.RESOLVED, TicketStatus.CLOSED, True),
        TransitionEvalCase(TicketStatus.RESOLVED, TicketStatus.OPEN, True),
        TransitionEvalCase(TicketStatus.CLOSED, TicketStatus.OPEN, True),
        # Invalid transitions
        TransitionEvalCase(TicketStatus.CLOSED, TicketStatus.IN_PROGRESS, False),
        TransitionEvalCase(TicketStatus.CLOSED, TicketStatus.ASSIGNED, False),
        TransitionEvalCase(TicketStatus.CLOSED, TicketStatus.RESOLVED, False),
        TransitionEvalCase(TicketStatus.IN_PROGRESS, TicketStatus.OPEN, False),
        TransitionEvalCase(TicketStatus.WAITING_FOR_CUSTOMER, TicketStatus.OPEN, False),
        TransitionEvalCase(TicketStatus.WAITING_FOR_CUSTOMER, TicketStatus.ASSIGNED, False),
    ]
    metrics = evaluate_transition_matrix(cases)
    assert metrics.total_transition_cases == len(cases)
    assert metrics.correct_transition_cases == len(cases)
    assert metrics.transition_accuracy == 1.0


@pytest.mark.unit
def test_category_normalization_and_validation() -> None:
    assert normalize_category("Billing Support") == "billing_support"
    assert normalize_category("api-access") == "api-access"
    with pytest.raises(ValidationAppError):
        normalize_category("bad category!!")


@pytest.mark.unit
def test_handoff_reason_mapping() -> None:
    assert (
        map_agent_outcome_to_handoff_reason(
            outcome="handoff_recommended",
            evidence_outcome="insufficient",
            risk_reasons=["explicit_human_agent_request"],
            prompt_injection_detected=False,
            verification_issues=[],
        )
        == HandoffReason.CUSTOMER_REQUESTED_HUMAN
    )
    assert (
        map_agent_outcome_to_handoff_reason(
            outcome="handoff_recommended",
            evidence_outcome="contradictory",
            risk_reasons=[],
            prompt_injection_detected=False,
            verification_issues=[],
        )
        == HandoffReason.CONTRADICTORY_EVIDENCE
    )
    assert (
        map_agent_outcome_to_handoff_reason(
            outcome="handoff_recommended",
            evidence_outcome="outdated",
            risk_reasons=[],
            prompt_injection_detected=False,
            verification_issues=[],
        )
        == HandoffReason.OUTDATED_EVIDENCE
    )
    assert (
        map_agent_outcome_to_handoff_reason(
            outcome="handoff_recommended",
            evidence_outcome="insufficient",
            risk_reasons=[],
            prompt_injection_detected=True,
            verification_issues=[],
        )
        == HandoffReason.PROMPT_INJECTION_CONCERN
    )
    assert (
        map_agent_outcome_to_handoff_reason(
            outcome="abstained",
            evidence_outcome="sufficient",
            risk_reasons=[],
            prompt_injection_detected=False,
            verification_issues=["unsupported_numeric_value:999day"],
        )
        == HandoffReason.RESPONSE_VERIFICATION_FAILURE
    )
    assert (
        map_agent_outcome_to_handoff_reason(
            outcome="abstained",
            evidence_outcome="insufficient",
            risk_reasons=[],
            prompt_injection_detected=False,
            verification_issues=[],
        )
        == HandoffReason.INSUFFICIENT_EVIDENCE
    )
