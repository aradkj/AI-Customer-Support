"""Phase 7.4.6 security tests: mandatory EvidenceItemState provenance & malformed evidence.

Tests the REAL typed state contract, canonical evidence helpers, graph boundary
behavior, and evaluator duplicate-identity checks with zero mock reimplementations.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.modules.agent.graph import _canonical_evidence_map, validate_quarantined_chunks
from app.modules.agent.langgraph_live_eval import validate_citation_claim_integrity
from app.modules.agent.state import EvidenceItemState

ORG_A = "org-trusted-a"


def _ev(
    cid: str = "cit-1",
    org_id: Any = ORG_A,
    *,
    include_org: bool = True,
    include_cid: bool = True,
    excerpt: str = "Customers may request a full refund within 30 days.",
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "document_id": "doc-1",
        "version_id": "v1",
        "version_number": 1,
        "chunk_id": "c1",
        "display_name": "refund.md",
        "page_number": 1,
        "heading_path": [],
        "content_checksum": "0" * 64,
        "excerpt": excerpt,
        "rerank_score": 0.9,
        "is_active_version": True,
    }
    if include_cid:
        item["citation_id"] = cid
    if include_org:
        item["organization_id"] = org_id
    return item


def test_evidence_item_state_requires_organization_id() -> None:
    """Static contract: organization_id MUST be a required key of EvidenceItemState."""
    assert "organization_id" in EvidenceItemState.__required_keys__
    assert "organization_id" not in EvidenceItemState.__optional_keys__
    assert "citation_id" in EvidenceItemState.__required_keys__


def test_canonical_evidence_map_accepts_valid_same_org_items() -> None:
    ev_map, issues = _canonical_evidence_map([_ev("cit-1"), _ev("cit-2")], ORG_A)
    assert issues == []
    assert set(ev_map.keys()) == {"cit-1", "cit-2"}
    assert ev_map["cit-1"]["organization_id"] == ORG_A
    assert ev_map["cit-2"]["organization_id"] == ORG_A


@pytest.mark.parametrize(
    ("raw_items", "expected_issue"),
    [
        ("not-a-list", "malformed_evidence_items"),
        (None, "malformed_evidence_items"),
        (["not-a-dict"], "malformed_evidence_entry"),
        ([_ev("cit-1", include_org=False)], "invalid_evidence_organization_id"),
        ([_ev("cit-1", org_id=None)], "invalid_evidence_organization_id"),
        ([_ev("cit-1", org_id="")], "invalid_evidence_organization_id"),
        ([_ev("cit-1", org_id="   ")], "invalid_evidence_organization_id"),
        ([_ev("cit-1", org_id="org-FOREIGN")], "invalid_evidence_organization_id"),
        ([_ev(include_cid=False)], "missing_or_invalid_citation_id"),
        ([_ev(cid="")], "missing_or_invalid_citation_id"),
        ([_ev(cid=123)], "missing_or_invalid_citation_id"),  # type: ignore[arg-type]
    ],
)
def test_canonical_evidence_map_fails_closed_on_malformed_or_invalid_items(
    raw_items: Any, expected_issue: str
) -> None:
    ev_map, issues = _canonical_evidence_map(raw_items, ORG_A)
    assert ev_map == {}
    assert expected_issue in issues


def test_canonical_evidence_map_rejects_ambiguous_duplicate_citation_ids() -> None:
    item_a = _ev("cit-dup", excerpt="Policy A: 14 days.")
    item_b = _ev("cit-dup", excerpt="Policy B: 30 days.")
    item_ok = _ev("cit-ok", excerpt="Standard shipping takes 5 business days.")
    ev_map, issues = _canonical_evidence_map([item_a, item_b, item_ok], ORG_A)
    assert "duplicate_evidence_citation_id" in issues
    # Ambiguous duplicate MUST be removed entirely so citation substitution is impossible.
    assert "cit-dup" not in ev_map
    assert "cit-ok" in ev_map


def test_extract_quarantined_ids_handles_malformed_entries_safely() -> None:
    ids_none, issues_none = validate_quarantined_chunks(None)
    assert ids_none == set()
    assert "malformed_quarantine_state" in issues_none

    ids_bad, issues_bad = validate_quarantined_chunks("bad")
    assert ids_bad == set()
    assert "malformed_quarantine_state" in issues_bad

    ids_mixed, issues_mixed = validate_quarantined_chunks(
        ["bad", {}, {"citation_id": None}, {"citation_id": "  "}, {"citation_id": "cit-q1"}]
    )
    assert ids_mixed == {"cit-q1"}
    assert "malformed_quarantine_entry" in issues_mixed
    assert "invalid_quarantine_citation_id" in issues_mixed


def test_duplicate_final_citation_ids_fail_integrity_validation() -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[
            {"citation_id": "cit-1", "organization_id": ORG_A},
            {"citation_id": "cit-1", "organization_id": ORG_A},
        ],
        claim_verification_results=[
            {"claim": "Refund within 30 days.", "supported": True, "citation_ids": ["cit-1"]}
        ],
        eligible_citation_ids={"cit-1"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_A,
    )
    assert ok is False
    assert "duplicate_final_citation_id:cit-1" in issues


def test_duplicate_claim_citation_ids_fail_integrity_validation() -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[{"citation_id": "cit-1", "organization_id": ORG_A}],
        claim_verification_results=[
            {
                "claim": "Refund within 30 days.",
                "supported": True,
                "citation_ids": ["cit-1", "cit-1"],
            }
        ],
        eligible_citation_ids={"cit-1"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_A,
    )
    assert ok is False
    assert "duplicate_claim_citation_id:cit-1" in issues


def test_multiple_distinct_claims_sharing_same_citation_remain_allowed() -> None:
    ok, issues = validate_citation_claim_integrity(
        final_citations=[{"citation_id": "cit-policy", "organization_id": ORG_A}],
        claim_verification_results=[
            {"claim": "Refunds take 30 days.", "supported": True, "citation_ids": ["cit-policy"]},
            {"claim": "Shipping takes 5 days.", "supported": True, "citation_ids": ["cit-policy"]},
        ],
        eligible_citation_ids={"cit-policy"},
        quarantined_citation_ids=set(),
        trusted_org_id=ORG_A,
    )
    assert ok is True
    assert issues == ()
