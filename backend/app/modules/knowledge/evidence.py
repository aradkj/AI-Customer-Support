"""Evidence sufficiency diagnostics and conservative contradiction detection."""

import re
from dataclasses import dataclass

# Conservative numeric-unit patterns for obvious attribute conflicts across sources.
_NUMERIC_CLAIM_RE = re.compile(
    r"\b(?P<attr>refunds?|returns?|warrant(?:y|ies)|trials?|retention|timeouts?|sla|"
    r"cancellations?|grace|windows?)\b"
    r"[^.\n]{0,40}?"
    r"(?P<value>\d+)\s*(?P<unit>day|days|hour|hours|month|months|year|years|minute|minutes|%)",
    re.IGNORECASE,
)


def _normalize_attr(attr: str) -> str:
    low = attr.lower()
    if low == "warranties":
        return "warranty"
    if low.endswith("s") and low != "sla":
        return low[:-1]
    return low


@dataclass(frozen=True)
class EvidenceSnippet:
    """Minimal chunk input for evidence quality and conflict analysis."""

    chunk_id: str
    document_id: str
    version_id: str
    content: str
    content_checksum: str
    score: float
    is_active_version: bool


@dataclass(frozen=True)
class ConflictDiagnostic:
    """Conservative diagnostic flagging potentially conflicting numeric facts across sources."""

    attribute: str
    values: tuple[str, ...]
    chunk_ids: tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class EvidenceDiagnostics:
    """Retrieval-level evidence quality diagnostics consumed by Phase 4 agent."""

    candidate_count: int
    relevant_count: int
    best_score: float
    source_diversity: int
    duplicate_ratio: float
    has_outdated_versions: bool
    is_sufficient: bool
    insufficient_reason: str | None
    conflicts: tuple[ConflictDiagnostic, ...]


def _normalize_unit(unit: str) -> str:
    return unit.lower().rstrip("s") if unit.lower() != "%" else "%"


def detect_conflicts(snippets: list[EvidenceSnippet]) -> tuple[ConflictDiagnostic, ...]:
    """Conservatively flag conflicting numeric values for the same attribute across documents.

    Never claims full semantic understanding; designed as a transparent baseline signal.
    """
    claims: dict[tuple[str, str], dict[str, set[str]]] = {}
    for s in snippets:
        for match in _NUMERIC_CLAIM_RE.finditer(s.content):
            attr = _normalize_attr(match.group("attr"))
            value = match.group("value")
            unit = _normalize_unit(match.group("unit"))
            key = (attr, unit)
            claims.setdefault(key, {}).setdefault(value, set()).add(s.chunk_id)

    conflicts: list[ConflictDiagnostic] = []
    for (attr, unit), val_map in sorted(claims.items()):
        if len(val_map) > 1:
            sorted_vals = tuple(sorted(f"{v} {unit}" for v in val_map))
            all_chunks = tuple(sorted({cid for cids in val_map.values() for cid in cids}))
            conflicts.append(
                ConflictDiagnostic(
                    attribute=attr,
                    values=sorted_vals,
                    chunk_ids=all_chunks,
                    explanation=(
                        f"Retrieved sources report differing values for '{attr}': "
                        f"{', '.join(sorted_vals)}."
                    ),
                )
            )
    return tuple(conflicts)


def assess_evidence(
    *,
    raw_candidate_count: int,
    selected: list[EvidenceSnippet],
    min_score_threshold: float,
    duplicate_dropped_count: int,
) -> EvidenceDiagnostics:
    """Compute explainable evidence sufficiency and conflict diagnostics."""
    total_considered = max(1, len(selected) + duplicate_dropped_count)
    dup_ratio = round(duplicate_dropped_count / total_considered, 4)
    best_score = max((s.score for s in selected), default=0.0)
    relevant = [s for s in selected if s.score >= min_score_threshold]
    doc_diversity = len({s.document_id for s in relevant})
    has_outdated = any(not s.is_active_version for s in selected)
    conflicts = detect_conflicts(relevant)

    if not selected:
        is_sufficient = False
        reason: str | None = "No eligible evidence candidates matched the query and filters."
    elif not relevant:
        is_sufficient = False
        reason = (
            f"Best retrieval score ({best_score:.4f}) is below minimum threshold "
            f"({min_score_threshold:.4f})."
        )
    else:
        is_sufficient = True
        reason = None

    return EvidenceDiagnostics(
        candidate_count=raw_candidate_count,
        relevant_count=len(relevant),
        best_score=round(best_score, 6),
        source_diversity=doc_diversity,
        duplicate_ratio=dup_ratio,
        has_outdated_versions=has_outdated,
        is_sufficient=is_sufficient,
        insufficient_reason=reason,
        conflicts=conflicts,
    )
