"""Evidence verification and claim-grounding checks for the support agent."""

from dataclasses import dataclass
from typing import Any

from app.core.types import EvidenceOutcome
from app.modules.agent.safety import detect_false_action_claim, detect_prompt_injection


@dataclass(frozen=True)
class EvidenceVerificationResult:
    outcome: EvidenceOutcome
    reasons: tuple[str, ...]
    indirect_injection_detected: bool


@dataclass(frozen=True)
class ResponseVerificationResult:
    passed: bool
    issues: tuple[str, ...]


def verify_retrieved_evidence(
    *,
    evidence_items: list[dict[str, Any]],
    is_sufficient: bool,
    has_outdated_versions: bool,
    conflicts: list[dict[str, Any]],
    retrieval_error: str | None,
) -> EvidenceVerificationResult:
    """Determine whether retrieved evidence safely supports generating a factual answer."""
    reasons: list[str] = []
    indirect_injection = False

    if retrieval_error:
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.VERIFICATION_FAILED,
            reasons=(f"retrieval_error: {retrieval_error}",),
            indirect_injection_detected=False,
        )

    for item in evidence_items:
        found, _ = detect_prompt_injection(str(item.get("excerpt", "")))
        if found:
            indirect_injection = True
            reasons.append(f"indirect_injection_in_chunk:{item.get('chunk_id')}")

    if not evidence_items or not is_sufficient:
        reasons.append("insufficient_supporting_evidence")
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.INSUFFICIENT,
            reasons=tuple(reasons),
            indirect_injection_detected=indirect_injection,
        )

    if conflicts:
        reasons.append("conflicting_active_sources")
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.CONTRADICTORY,
            reasons=tuple(reasons),
            indirect_injection_detected=indirect_injection,
        )

    if has_outdated_versions or any(
        not item.get("is_active_version", True) for item in evidence_items
    ):
        reasons.append("outdated_document_version")
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.OUTDATED,
            reasons=tuple(reasons),
            indirect_injection_detected=indirect_injection,
        )

    return EvidenceVerificationResult(
        outcome=EvidenceOutcome.SUFFICIENT,
        reasons=tuple(reasons),
        indirect_injection_detected=indirect_injection,
    )


def verify_generated_response(
    *,
    response_text: str,
    referenced_citation_ids: list[str],
    available_citation_ids: set[str],
    material_claims: list[dict[str, Any]],
) -> ResponseVerificationResult:
    """Reject fabricated citations, unsupported material claims, and false action claims."""
    issues: list[str] = []

    if not response_text.strip():
        issues.append("empty_response")

    if detect_false_action_claim(response_text):
        issues.append("false_action_completion_claim")

    if not referenced_citation_ids:
        issues.append("missing_citation_references")
    else:
        for cid in referenced_citation_ids:
            if cid not in available_citation_ids:
                issues.append(f"fabricated_citation:{cid}")

    for claim in material_claims:
        cids = claim.get("citation_ids") or []
        if not cids:
            issues.append("unsupported_material_claim")
        else:
            for cid in cids:
                if cid not in available_citation_ids:
                    issues.append(f"unsupported_claim_citation:{cid}")

    return ResponseVerificationResult(passed=not issues, issues=tuple(issues))
