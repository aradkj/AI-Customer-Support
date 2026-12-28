"""Evidence security screening, quarantine, exact response coverage & claim verification.

Verification scope and honest limitations:
- Application-enforced exact response coverage:
  * Independently segments the generated response into factual units (EN/FA sentences,
    semicolon-separated propositions, bullet/numbered items, parenthetical statements,
    and compound clauses) while protecting decimals and common abbreviations.
  * Every material claim MUST provide a non-empty `response_span` that is an exact,
    unique, non-overlapping substring of `response_text` and consistent with `claim`.
  * Substring containment is NEVER accepted for coverage: each factual unit must
    match a verified claim span under exact normalized equality (ignoring only case,
    bullet prefix, trailing punctuation, and repeated whitespace).
  * If a model omits `response_span`, provides a partial span, or omits a factual unit
    from `material_claims`, verification fails closed.
- Mandatory evidence contract:
  * `evidence_by_citation` is mandatory and must be non-empty.
  * Quarantined, inactive-version, missing, or unreferenced citations fail closed.
- Deterministic claim-support baseline catches:
  * indirect prompt-injection patterns in retrieved chunks (quarantined before generation),
  * fabricated / unsupplied / unreferenced / quarantined / outdated citations,
  * unsupported numeric values, durations, percentages, and currency amounts,
  * ungrounded guarantee, absolutist, scope, condition, or channel assertions,
  * negation polarity mismatches against cited excerpts,
  * insufficient meaningful content-term grounding (with light plural stemming),
  * false external-action completion claims.
- Honest limitation: This deterministic baseline does NOT claim general-purpose
  semantic NLI entailment. Material claims whose relationship to cited evidence cannot
  be reliably established fail closed.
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

_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s+")
_ABBREV_RE = re.compile(r"\b(?:e\.g|i\.e|mr|mrs|ms|dr|vs|etc|inc|ltd|no|st)\.", re.IGNORECASE)
_DECIMAL_RE = re.compile(r"(\d)\.(\d)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?؟؛;])\s+")
_PARENTHETICAL_RE = re.compile(r"\(([^()]{4,})\)")

_CONJUNCTION_SPLIT_RE = re.compile(
    r"(?:,\s*|\s+)"
    r"(?:and|but|yet|while|whereas|however|moreover|furthermore|additionally|also|nor|"
    r"و|اما|ولی|همچنین|علاوه\s+بر\s+این)"
    r"\s+",
    re.IGNORECASE,
)

# Strictly narrow allowlist of pure polite filler / greeting units that carry no factual claim.
_PERMITTED_NON_FACTUAL = frozenset(
    {
        "thank you",
        "thanks",
        "you are welcome",
        "you're welcome",
        "please let me know if you have any questions",
        "please let me know if you have any other questions",
        "happy to help",
        "ممنون",
        "سپاسگزارم",
        "خواهش میکنم",
        "خواهش می‌کنم",
    }
)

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
        "available",
        "receive",
        "request",
        "through",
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
    "automatically",
    "automatic",
    "never expires",
    "no questions asked",
    "without any conditions",
    "without conditions",
    "every product",
    "every subscription",
    "every customer",
    "all customers",
    "free shipping",
    "mobile application",
    "mobile app",
    "تضمین",
    "نامحدود",
    "خودکار",
    "همیشه",
    "ارسال رایگان",
    "اپلیکیشن موبایل",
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
    response_span: str | None = None


@dataclass(frozen=True)
class ResponseVerificationResult:
    passed: bool
    issues: tuple[str, ...]
    claim_results: tuple[ClaimVerificationDetail, ...] = ()
    factual_unit_count: int = 0
    covered_unit_count: int = 0


def _normalize_number(num_str: str) -> str:
    cleaned = num_str.replace(",", "")
    return cleaned.rstrip("0").rstrip(".") if "." in cleaned else cleaned


def _normalize_unit(unit: str) -> str:
    u = unit.lower().strip()
    if u in {"%", "percent"}:
        return "%"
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


def _light_stem(token: str) -> str:
    t = token.lower()
    if len(t) > 4 and t.isascii() and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def _extract_content_terms(text: str) -> set[str]:
    return {
        _light_stem(tok)
        for tok in _TOKEN_RE.findall(text)
        if tok.lower() not in _STOPWORDS and len(tok) >= 3
    }


def _has_negation(text: str) -> bool:
    lowered = f" {text.lower()} "
    return any(term in lowered for term in _NEGATION_TERMS)


def _normalize_for_match(text: str) -> str:
    cleaned = _BULLET_PREFIX_RE.sub("", text).strip()
    cleaned = re.sub(r"[.!?,،؟؛;:]+$", "", cleaned)
    return " ".join(cleaned.lower().split())


def is_permitted_non_factual(unit: str) -> bool:
    """Return True only for explicitly allowlisted polite filler/greetings."""
    return _normalize_for_match(unit) in _PERMITTED_NON_FACTUAL


def _split_compound_clauses(sentence: str) -> list[str]:
    """Split compound clauses on coordinating conjunctions when both sides have >= 2 words."""
    pieces: list[str] = []
    start = 0
    for match in _CONJUNCTION_SPLIT_RE.finditer(sentence):
        left = sentence[start : match.start()].strip()
        right = sentence[match.end() :].strip()
        if len(left.split()) >= 2 and len(right.split()) >= 2:
            pieces.append(left)
            start = match.end()
    tail = sentence[start:].strip()
    if tail:
        pieces.append(tail)
    return pieces


def segment_response_units(response_text: str) -> list[str]:
    """Conservatively split EN/FA response into atomic factual verification units.

    Protects decimal numbers and common abbreviations, strips bullet prefixes,
    extracts parenthetical remarks, splits on sentence/semicolon boundaries, and
    splits compound clauses on EN/FA coordinating conjunctions.
    """
    if not response_text or not response_text.strip():
        return []

    units: list[str] = []
    dot_placeholder = "\u2024"  # ONE DOT LEADER placeholder during splitting

    for raw_line in response_text.splitlines():
        line = _BULLET_PREFIX_RE.sub("", raw_line).strip()
        if not line:
            continue

        # Extract parenthetical remarks conservatively as separate units.
        parentheticals = [m.group(1).strip() for m in _PARENTHETICAL_RE.finditer(line)]
        cleaned_line = _PARENTHETICAL_RE.sub("", line).strip()

        protected = _DECIMAL_RE.sub(rf"\1{dot_placeholder}\2", cleaned_line)
        protected = _ABBREV_RE.sub(lambda m: m.group(0).replace(".", dot_placeholder), protected)
        for part in _SENTENCE_SPLIT_RE.split(protected):
            restored = part.replace(dot_placeholder, ".").strip()
            if not restored:
                continue
            for clause in _split_compound_clauses(restored):
                if clause and not is_permitted_non_factual(clause):
                    units.append(clause)

        for paren in parentheticals:
            for clause in _split_compound_clauses(paren):
                if clause and not is_permitted_non_factual(clause):
                    units.append(clause)

    return units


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
    """Verify a single material claim against resolved cited excerpt texts (fail-closed)."""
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

    # 2. Absolutist, guarantee, scope, condition & channel terms must exist in cited evidence.
    for term in _STRONG_GUARANTEE_TERMS:
        if term in claim_lower and term not in combined_lower:
            issues.append(f"unsupported_guarantee_term:{term}")

    # 3. Conservative negation mismatch check.
    if _has_negation(claim_text) != _has_negation(combined):
        issues.append("claim_negation_mismatch")

    # 4. Strict meaningful content-term grounding (with light plural stemming).
    claim_terms = _extract_content_terms(claim_text)
    evidence_terms = _extract_content_terms(combined)
    if claim_terms:
        overlap = claim_terms.intersection(evidence_terms)
        ratio = len(overlap) / len(claim_terms)
        if not overlap or (len(claim_terms) >= 2 and ratio < 0.70):
            issues.append("claim_not_grounded_in_cited_evidence")

    return not issues, issues


def _validate_required_claim_spans(
    response_text: str,
    raw_claims: list[dict[str, Any]],
) -> tuple[list[tuple[int, int]], list[str]]:
    """Require exact, unique, non-overlapping response_span substrings on every claim."""
    intervals: list[tuple[int, int]] = []
    issues: list[str] = []
    seen_spans: set[str] = set()

    for raw_claim in raw_claims:
        if not isinstance(raw_claim, dict):
            continue
        if "response_span" not in raw_claim or raw_claim.get("response_span") is None:
            issues.append("missing_claim_span")
            continue
        span = raw_claim.get("response_span")
        if not isinstance(span, str) or not span.strip():
            issues.append("malformed_claim_span")
            continue
        norm_span = span.strip()
        if norm_span in seen_spans:
            issues.append("duplicate_claim_span")
            continue
        idx = response_text.find(norm_span)
        if idx == -1:
            issues.append("claim_span_not_in_response")
            continue
        seen_spans.add(norm_span)
        start, end = idx, idx + len(norm_span)
        for p_start, p_end in intervals:
            if max(start, p_start) < min(end, p_end):
                issues.append("overlapping_claim_span")
                break
        intervals.append((start, end))

    return intervals, issues


def verify_generated_response(
    *,
    response_text: str,
    referenced_citation_ids: list[str],
    available_citation_ids: set[str],
    material_claims: list[dict[str, Any]],
    evidence_by_citation: dict[str, dict[str, Any]],
    quarantined_citation_ids: set[str] | None = None,
) -> ResponseVerificationResult:
    """Fail-closed response verification requiring exact span coverage and mandatory evidence."""
    issues: list[str] = []
    claim_results: list[ClaimVerificationDetail] = []
    ref_set = set(referenced_citation_ids)
    quarantined_set = quarantined_citation_ids or set()

    if not response_text.strip():
        return ResponseVerificationResult(passed=False, issues=("empty_response",))

    # Mandatory evidence contract: callers can never omit evidence records.
    if not isinstance(evidence_by_citation, dict) or not evidence_by_citation:
        return ResponseVerificationResult(
            passed=False,
            issues=("missing_evidence_records",),
        )

    if detect_false_action_claim(response_text):
        issues.append("false_action_completion_claim")

    if not referenced_citation_ids:
        issues.append("missing_citation_references")
    else:
        for cid in referenced_citation_ids:
            if cid in quarantined_set:
                issues.append(f"claim_cites_quarantined_evidence:{cid}")
            elif cid not in available_citation_ids:
                issues.append(f"fabricated_citation:{cid}")
            elif cid not in evidence_by_citation:
                issues.append(f"missing_evidence_record:{cid}")

    # Response-level numeric & guarantee check against supplied referenced evidence.
    ref_excerpts = [
        str(evidence_by_citation[cid].get("excerpt", ""))
        for cid in ref_set
        if cid in evidence_by_citation
        and cid in available_citation_ids
        and cid not in quarantined_set
        and evidence_by_citation[cid].get("is_active_version", True)
    ]
    if ref_excerpts:
        combined_ref = "\n".join(ref_excerpts)
        combined_ref_lower = combined_ref.lower()
        resp_lower = response_text.lower()
        # Strip bullet/numbered list prefixes before response-level numeric extraction
        # so list markers like "1." and "2." are not treated as unsupported numeric facts.
        stripped_resp = "\n".join(
            _BULLET_PREFIX_RE.sub("", line) for line in response_text.splitlines()
        )
        resp_nums = _extract_numeric_facts(stripped_resp)
        ev_nums = _extract_numeric_facts(combined_ref)
        ev_raw = {n for n, _ in ev_nums}
        for num, unit in sorted(resp_nums):
            if unit:
                if (num, unit) not in ev_nums:
                    issues.append(f"unsupported_response_numeric_value:{num}{unit}")
            elif num not in ev_raw:
                issues.append(f"unsupported_response_numeric_value:{num}")
        for term in _STRONG_GUARANTEE_TERMS:
            if term in resp_lower and term not in combined_ref_lower:
                issues.append(f"unsupported_response_guarantee_term:{term}")

    if not isinstance(material_claims, list):
        return ResponseVerificationResult(
            passed=False,
            issues=(*issues, "malformed_material_claims"),
        )

    # Mandatory span validation (presence, exact substring, uniqueness, non-overlap).
    _intervals, span_issues = _validate_required_claim_spans(response_text, material_claims)
    issues.extend(span_issues)

    # Validate each claim independently against resolved eligible evidence.
    verified_span_norms: set[str] = set()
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
        span_raw = raw_claim.get("response_span")
        span_text = span_raw.strip() if isinstance(span_raw, str) and span_raw.strip() else None
        cids = [str(c) for c in (raw_claim.get("citation_ids") or []) if str(c).strip()]
        c_issues: list[str] = []

        if not claim_text:
            c_issues.append("empty_material_claim")

        if span_text is None:
            c_issues.append("missing_claim_span")
        elif response_text.find(span_text) == -1:
            c_issues.append("claim_span_not_in_response")
        elif claim_text and _normalize_for_match(claim_text) != _normalize_for_match(span_text):
            c_issues.append("claim_text_span_mismatch")

        if not cids:
            c_issues.append("unsupported_material_claim")
        else:
            for cid in cids:
                if cid in quarantined_set:
                    c_issues.append(f"claim_cites_quarantined_evidence:{cid}")
                    continue
                if cid not in available_citation_ids:
                    c_issues.append(f"unsupported_claim_citation:{cid}")
                    continue
                if cid not in ref_set:
                    c_issues.append(f"claim_citation_not_in_referenced_set:{cid}")
                    continue
                ev_item = evidence_by_citation.get(cid)
                if ev_item is None:
                    c_issues.append(f"missing_evidence_record:{cid}")
                    continue
                if not ev_item.get("is_active_version", True):
                    c_issues.append(f"claim_cites_outdated_version:{cid}")
                    continue
                excerpt_txt = str(ev_item.get("excerpt", ""))
                # Check each citation individually so bad citations cannot hide behind good ones.
                if claim_text:
                    single_ok, single_issues = verify_claim_against_excerpts(
                        claim_text, [excerpt_txt]
                    )
                    if not single_ok:
                        c_issues.extend(single_issues)

        if c_issues:
            issues.extend(c_issues)
        elif span_text is not None:
            verified_span_norms.add(_normalize_for_match(span_text))

        claim_results.append(
            ClaimVerificationDetail(
                claim=claim_text,
                citation_ids=tuple(cids),
                supported=not c_issues,
                issues=tuple(c_issues),
                response_span=span_text,
            )
        )

    # Exact unit-to-span coverage: NO substring containment permitted.
    factual_units = segment_response_units(response_text)
    covered_count = 0
    if factual_units and not material_claims:
        issues.append("missing_claim_coverage")
    else:
        for unit in factual_units:
            norm_unit = _normalize_for_match(unit)
            if norm_unit in verified_span_norms:
                covered_count += 1
            else:
                issues.append(f"uncovered_factual_unit:{norm_unit[:48]}")

    return ResponseVerificationResult(
        passed=not issues,
        issues=tuple(dict.fromkeys(issues)),
        claim_results=tuple(claim_results),
        factual_unit_count=len(factual_units),
        covered_unit_count=covered_count,
    )
