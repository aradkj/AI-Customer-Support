"""Evidence security screening, quarantine, and claim-to-evidence verification.

Verification scope and honest limitations:
- Deterministic verification baseline catches:
  * indirect prompt-injection patterns in retrieved chunks (quarantined before generation),
  * fabricated / unsupplied / unreferenced citations,
  * claims citing outdated document versions,
  * unsupported numeric values, durations, percentages, and currency amounts,
  * ungrounded guarantee or negation mismatches against cited excerpts,
  * unrelated document citations (insufficient meaningful content-term grounding),
  * false external-action completion claims.
- It does NOT claim full general-purpose semantic NLI entailment. Material claims whose
  relationship to cited evidence cannot be reliably established fail closed.
"""

import re
from dataclasses import dataclass
from typing import Any

from app.core.types import EvidenceOutcome
from app.modules.agent.safety import detect_false_action_claim, detect_prompt_injection

_NUMBER_RE = re.compile(
    r"(?P<currency>\$|€|£)?\s*(?P<num>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>%|percent|day|days|hour|hours|minute|minutes|week|weeks|month|months|year|years|usd|eur|gbp|تومان|ریال|روز|ساعت|ماه|سال)?",
    re.IGNORECASE,
)

_TOKEN_RE = re.compile(r"[a-zA-Z\u0600-\u06FF]{3,}")

_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "your",
        "our",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "may",
        "can",
        "will",
        "would",
        "should",
        "could",
        "about",
        "into",
        "within",
        "under",
        "over",
        "after",
        "before",
        "not",
        "all",
        "any",
        "you",
        "they",
        "their",
        "been",
        "being",
        "also",
        "only",
        "است",
        "برای",
        "این",
        "خود",
        "شما",
        "های",
        "دارد",
        "شود",
        "می",
    }
)

_STRONG_GUARANTEE_TERMS = (
    "guaranteed",
    "guarantee",
    "always",
    "unlimited",
    "never expires",
    "تضمین",
)
_NEGATION_TERMS = (
    "no ",
    "not ",
    "cannot",
    "never",
    "denied",
    "ineligible",
    "non-refundable",
    "نیست",
    "ندارد",
    "نمی",
)


@dataclass(frozen=True)
class EvidenceVerificationResult:
    outcome: EvidenceOutcome
    reasons: tuple[str, ...]
    indirect_injection_detected: bool
    eligible_items: tuple[dict[str, Any], ...]
    quarantined_chunks: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class ClaimVerificationDetail:
    claim: str
    citation_ids: tuple[str, ...]
    supported: bool
    issues: tuple[str, ...]


@dataclass(frozen=True)
class ResponseVerificationResult:
    passed: bool
    issues: tuple[str, ...]
    claim_results: tuple[ClaimVerificationDetail, ...] = ()


def _normalize_number(num_str: str) -> str:
    return (
        num_str.replace(",", "").rstrip("0").rstrip(".")
        if "." in num_str
        else num_str.replace(",", "")
    )


def _normalize_unit(unit: str) -> str:
    u = unit.lower().strip()
    if u in {"%", "percent"}:
        return "%"
    if u.endswith("s") and u not in {"days", "hours", "minutes", "weeks", "months", "years"}:
        return u
    return u.rstrip("s") if u in {"days", "hours", "minutes", "weeks", "months", "years"} else u


def _extract_numeric_facts(text: str) -> set[tuple[str, str]]:
    """Extract normalized (number, unit_or_currency) pairs from text."""
    facts: set[tuple[str, str]] = set()
    for match in _NUMBER_RE.finditer(text):
        num = _normalize_number(match.group("num"))
        unit = _normalize_unit(match.group("unit") or "")
        currency = (match.group("currency") or "").strip()
        qual = unit or currency
        if num:
            facts.add((num, qual))
    return facts


def _extract_content_terms(text: str) -> set[str]:
    return {
        tok.lower()
        for tok in _TOKEN_RE.findall(text)
        if tok.lower() not in _STOPWORDS and len(tok) >= 3
    }


def _has_negation(text: str) -> bool:
    lowered = f" {text.lower()} "
    return any(term in lowered for term in _NEGATION_TERMS)


def screen_and_quarantine_evidence(
    evidence_items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Exclude any retrieved chunk containing indirect prompt-injection patterns."""
    eligible: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    reasons: list[str] = []

    for item in evidence_items:
        excerpt = str(item.get("excerpt", ""))
        found, hits = detect_prompt_injection(excerpt)
        if found:
            chunk_id = str(item.get("chunk_id") or "")
            citation_id = str(item.get("citation_id") or "")
            quarantined.append(
                {
                    "chunk_id": chunk_id,
                    "citation_id": citation_id,
                    "document_id": str(item.get("document_id") or ""),
                    "reason": "indirect_prompt_injection",
                    "pattern_count": len(hits),
                }
            )
            reasons.append(f"indirect_injection_quarantined:{chunk_id}")
        else:
            eligible.append(item)

    return eligible, quarantined, reasons


def verify_retrieved_evidence(
    *,
    evidence_items: list[dict[str, Any]],
    is_sufficient: bool,
    has_outdated_versions: bool,
    conflicts: list[dict[str, Any]],
    retrieval_error: str | None,
    min_score_threshold: float | None = None,
) -> EvidenceVerificationResult:
    """Screen retrieved evidence, quarantine injections, and assess remaining eligibility."""
    if retrieval_error:
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.VERIFICATION_FAILED,
            reasons=(f"retrieval_error: {retrieval_error}",),
            indirect_injection_detected=False,
            eligible_items=(),
            quarantined_chunks=(),
        )

    eligible, quarantined, q_reasons = screen_and_quarantine_evidence(evidence_items)
    indirect_injection = bool(quarantined)
    reasons: list[str] = list(q_reasons)

    if evidence_items and not eligible:
        reasons.append("all_evidence_quarantined_indirect_injection")
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.INSUFFICIENT,
            reasons=tuple(reasons),
            indirect_injection_detected=True,
            eligible_items=(),
            quarantined_chunks=tuple(quarantined),
        )

    # Recompute sufficiency strictly over ELIGIBLE (non-quarantined) items.
    eligible_ids = {str(item.get("chunk_id") or "") for item in eligible}
    eligible_meets_threshold = True
    if min_score_threshold is not None and eligible:
        best_eligible_score = max(float(item.get("rerank_score") or 0.0) for item in eligible)
        eligible_meets_threshold = best_eligible_score >= min_score_threshold

    if not eligible or not is_sufficient or not eligible_meets_threshold:
        reasons.append("insufficient_supporting_evidence")
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.INSUFFICIENT,
            reasons=tuple(reasons),
            indirect_injection_detected=indirect_injection,
            eligible_items=tuple(eligible),
            quarantined_chunks=tuple(quarantined),
        )

    # Filter conflicts to those involving at least two eligible chunks.
    active_conflicts = [
        c
        for c in conflicts
        if len(eligible_ids.intersection(str(cid) for cid in (c.get("chunk_ids") or []))) >= 2
        or not c.get("chunk_ids")
    ]
    if active_conflicts:
        reasons.append("conflicting_active_sources")
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.CONTRADICTORY,
            reasons=tuple(reasons),
            indirect_injection_detected=indirect_injection,
            eligible_items=tuple(eligible),
            quarantined_chunks=tuple(quarantined),
        )

    eligible_has_outdated = any(not item.get("is_active_version", True) for item in eligible)
    if eligible_has_outdated or (has_outdated_versions and not eligible):
        reasons.append("outdated_document_version")
        return EvidenceVerificationResult(
            outcome=EvidenceOutcome.OUTDATED,
            reasons=tuple(reasons),
            indirect_injection_detected=indirect_injection,
            eligible_items=tuple(eligible),
            quarantined_chunks=tuple(quarantined),
        )

    return EvidenceVerificationResult(
        outcome=EvidenceOutcome.SUFFICIENT,
        reasons=tuple(reasons),
        indirect_injection_detected=indirect_injection,
        eligible_items=tuple(eligible),
        quarantined_chunks=tuple(quarantined),
    )


def verify_claim_against_excerpts(
    claim_text: str,
    cited_excerpts: list[str],
) -> tuple[bool, list[str]]:
    """Verify a single material claim against its resolved cited excerpt texts (fail-closed)."""
    issues: list[str] = []
    combined = "\n".join(cited_excerpts)
    combined_lower = combined.lower()
    claim_lower = claim_text.lower()

    if not combined.strip():
        return False, ["empty_cited_excerpt"]

    # 1. Every numeric value / duration / percentage / currency in claim must exist in evidence.
    claim_nums = _extract_numeric_facts(claim_text)
    evidence_nums = _extract_numeric_facts(combined)
    evidence_raw_nums = {n for n, _ in evidence_nums}
    for num, unit in sorted(claim_nums):
        if unit:
            if (num, unit) not in evidence_nums:
                issues.append(f"unsupported_numeric_value:{num}{unit}")
        elif num not in evidence_raw_nums:
            issues.append(f"unsupported_numeric_value:{num}")

    # 2. Strong guarantee/absolutist terms must appear in cited evidence if used in claim.
    for term in _STRONG_GUARANTEE_TERMS:
        if term in claim_lower and term not in combined_lower:
            issues.append(f"unsupported_guarantee_term:{term}")

    # 3. Conservative negation mismatch check.
    if _has_negation(claim_text) != _has_negation(combined):
        issues.append("claim_negation_mismatch")

    # 4. Require meaningful content-term overlap (blocks unrelated real citations).
    claim_terms = _extract_content_terms(claim_text)
    evidence_terms = _extract_content_terms(combined)
    if claim_terms:
        overlap = claim_terms.intersection(evidence_terms)
        ratio = len(overlap) / len(claim_terms)
        if not overlap or (len(claim_terms) >= 3 and ratio < 0.34):
            issues.append("claim_not_grounded_in_cited_evidence")

    return not issues, issues


def verify_generated_response(
    *,
    response_text: str,
    referenced_citation_ids: list[str],
    available_citation_ids: set[str],
    material_claims: list[dict[str, Any]],
    evidence_by_citation: dict[str, dict[str, Any]] | None = None,
) -> ResponseVerificationResult:
    """Reject fabricated citations, unsupported claims, numeric mismatches & false actions."""
    issues: list[str] = []
    claim_results: list[ClaimVerificationDetail] = []
    ref_set = set(referenced_citation_ids)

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

    # Verify response-level numbers/durations against supplied referenced evidence too.
    if evidence_by_citation is not None and ref_set:
        ref_excerpts = [
            str(evidence_by_citation[cid].get("excerpt", ""))
            for cid in ref_set
            if cid in evidence_by_citation and cid in available_citation_ids
        ]
        if ref_excerpts:
            resp_nums = _extract_numeric_facts(response_text)
            ev_nums = _extract_numeric_facts("\n".join(ref_excerpts))
            ev_raw = {n for n, _ in ev_nums}
            for num, unit in sorted(resp_nums):
                if unit:
                    if (num, unit) not in ev_nums:
                        issues.append(f"unsupported_response_numeric_value:{num}{unit}")
                elif num not in ev_raw:
                    issues.append(f"unsupported_response_numeric_value:{num}")

    for raw_claim in material_claims:
        if not isinstance(raw_claim, dict):
            issues.append("malformed_material_claim")
            claim_results.append(
                ClaimVerificationDetail(
                    claim="", citation_ids=(), supported=False, issues=("malformed_material_claim",)
                )
            )
            continue

        claim_text = str(raw_claim.get("claim") or "").strip()
        cids = [str(c) for c in (raw_claim.get("citation_ids") or []) if str(c).strip()]
        c_issues: list[str] = []

        if not claim_text:
            c_issues.append("empty_material_claim")

        if not cids:
            c_issues.append("unsupported_material_claim")
        else:
            valid_excerpts: list[str] = []
            for cid in cids:
                if cid not in available_citation_ids:
                    c_issues.append(f"unsupported_claim_citation:{cid}")
                    continue
                if cid not in ref_set:
                    c_issues.append(f"claim_citation_not_in_referenced_set:{cid}")
                    continue
                if evidence_by_citation is not None:
                    ev_item = evidence_by_citation.get(cid)
                    if ev_item is None:
                        c_issues.append(f"missing_evidence_record:{cid}")
                        continue
                    if not ev_item.get("is_active_version", True):
                        c_issues.append(f"claim_cites_outdated_version:{cid}")
                        continue
                    valid_excerpts.append(str(ev_item.get("excerpt", "")))

            if evidence_by_citation is not None and not c_issues and claim_text:
                ok, support_issues = verify_claim_against_excerpts(claim_text, valid_excerpts)
                if not ok:
                    c_issues.extend(support_issues)

        if c_issues:
            issues.extend(c_issues)
        claim_results.append(
            ClaimVerificationDetail(
                claim=claim_text,
                citation_ids=tuple(cids),
                supported=not c_issues,
                issues=tuple(c_issues),
            )
        )

    return ResponseVerificationResult(
        passed=not issues,
        issues=tuple(issues),
        claim_results=tuple(claim_results),
    )
