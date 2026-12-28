"""Deterministic ticketing & human-handoff evaluation metrics."""

from dataclasses import dataclass

from app.core.types import TicketStatus
from app.modules.tickets.service import is_valid_transition


@dataclass(frozen=True)
class TransitionEvalCase:
    current: TicketStatus
    target: TicketStatus
    expected_allowed: bool


@dataclass(frozen=True)
class TicketingEvalMetrics:
    total_transition_cases: int
    correct_transition_cases: int
    transition_accuracy: float


def evaluate_transition_matrix(cases: list[TransitionEvalCase]) -> TicketingEvalMetrics:
    correct = sum(
        1 for c in cases if is_valid_transition(c.current, c.target) == c.expected_allowed
    )
    total = len(cases)
    return TicketingEvalMetrics(
        total_transition_cases=total,
        correct_transition_cases=correct,
        transition_accuracy=round(correct / max(1, total), 4),
    )
