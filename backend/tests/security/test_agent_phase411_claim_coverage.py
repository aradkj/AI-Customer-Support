"""Phase 4.1.1 adversarial regression tests for complete response claim coverage."""

import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.ai.contracts import (
    ChatRequest,
    ChatResponse,
    ModelDescriptor,
    ProviderCapabilities,
    ProviderHealth,
    UsageMetadata,
)
from app.core.types import AICapability, ProviderHealthState, ProviderLocality
from app.modules.agent.evidence import segment_response_units, verify_generated_response
from tests.conftest import auth_headers, create_org, register_and_login

_CIT_RE = re.compile(r'citation_id="(cit:[^"]+)"')


def _ev(
    chunk_id: str,
    excerpt: str,
    *,
    active: bool = True,
) -> dict[str, Any]:
    return {
        "citation_id": f"cit:v1:{chunk_id}",
        "document_id": f"doc-{chunk_id}",
        "version_id": "v1",
        "version_number": 1,
        "chunk_id": chunk_id,
        "display_name": f"{chunk_id}.md",
        "page_number": 1,
        "heading_path": [],
        "content_checksum": "abc",
        "excerpt": excerpt,
        "rerank_score": 0.9,
        "is_active_version": active,
    }


@pytest.mark.unit
def test_empty_material_claims_cannot_bypass_verification() -> None:
    refund = _ev("c1", "Customers may request a full refund within 30 days.")
    ev_map = {refund["citation_id"]: refund}

    # Exact audit bypass example
    res = verify_generated_response(
        response_text="We provide free shipping and unlimited support to every customer.",
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=set(ev_map.keys()),
        material_claims=[],
        evidence_by_citation=ev_map,
    )
    assert res.passed is False
    assert "missing_claim_coverage" in res.issues
    assert res.covered_unit_count == 0
    assert res.factual_unit_count >= 1


@pytest.mark.unit
def test_partial_sentence_bullet_compound_and_persian_coverage_fail_closed() -> None:
    refund = _ev("c1", "Customers may request a full refund within 30 days of purchase.")
    fa_ev = _ev("c2", "مشتریان می‌توانند ظرف ۳۰ روز درخواست بازگشت وجه دهند.")
    ev_map = {refund["citation_id"]: refund, fa_ev["citation_id"]: fa_ev}
    avail = set(ev_map.keys())

    # 1. Two factual sentences, only one covered
    partial = verify_generated_response(
        response_text=(
            "Customers may request a full refund within 30 days. "
            "We also provide free overnight shipping."
        ),
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "Customers may request a full refund within 30 days.",
                "citation_ids": [refund["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert partial.passed is False
    assert any(i.startswith("uncovered_factual_unit:") for i in partial.issues)

    # 2. Bullet list where second bullet is omitted
    bullet_bad = verify_generated_response(
        response_text=(
            "- Customers may request a full refund within 30 days.\n"
            "- Every customer gets a lifetime warranty."
        ),
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "Customers may request a full refund within 30 days.",
                "citation_ids": [refund["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert bullet_bad.passed is False
    assert any(i.startswith("uncovered_factual_unit:") for i in bullet_bad.issues)

    # 3. Compound sentence splits conservatively
    compound = segment_response_units(
        "Customers may request a refund within 30 days and we ship every item free."
    )
    assert len(compound) == 2

    # 4. Persian multi-sentence response with only first sentence covered
    fa_partial = verify_generated_response(
        response_text="مشتریان می‌توانند ظرف ۳۰ روز درخواست بازگشت وجه دهند. ارسال رایگان است.",
        referenced_citation_ids=[fa_ev["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "مشتریان می‌توانند ظرف ۳۰ روز درخواست بازگشت وجه دهند.",
                "response_span": "مشتریان می‌توانند ظرف ۳۰ روز درخواست بازگشت وجه دهند.",
                "citation_ids": [fa_ev["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert fa_partial.passed is False
    assert any(i.startswith("uncovered_factual_unit:") for i in fa_partial.issues)


@pytest.mark.unit
def test_span_integrity_and_segmentation_edge_cases() -> None:
    refund = _ev("c1", "Customers may request a full refund within 30 days.")
    ev_map = {refund["citation_id"]: refund}
    avail = set(ev_map.keys())

    # Decimals & abbreviations must NOT break sentence splitting
    units = segment_response_units("Version 2.5 supports e.g. annual plans. Refunds take 30 days.")
    assert len(units) == 2
    assert "2.5" in units[0]
    assert "e.g." in units[0]

    # Non-existent span
    bad_span = verify_generated_response(
        response_text="Customers may request a full refund within 30 days.",
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "Text that does not exist in response.",
                "citation_ids": [refund["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert bad_span.passed is False
    assert "claim_span_not_in_response" in bad_span.issues

    # Duplicate span
    dup_span = verify_generated_response(
        response_text="Customers may request a full refund within 30 days.",
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "Customers may request a full refund within 30 days.",
                "citation_ids": [refund["citation_id"]],
            },
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "Customers may request a full refund within 30 days.",
                "citation_ids": [refund["citation_id"]],
            },
        ],
        evidence_by_citation=ev_map,
    )
    assert dup_span.passed is False
    assert "duplicate_claim_span" in dup_span.issues

    # Overlapping span
    overlap_span = verify_generated_response(
        response_text="Customers may request a full refund within 30 days.",
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "Customers may request a full refund",
                "citation_ids": [refund["citation_id"]],
            },
            {
                "claim": "full refund within 30 days.",
                "response_span": "full refund within 30 days.",
                "citation_ids": [refund["citation_id"]],
            },
        ],
        evidence_by_citation=ev_map,
    )
    assert overlap_span.passed is False
    assert "overlapping_claim_span" in overlap_span.issues

    # Empty/whitespace span
    empty_span = verify_generated_response(
        response_text="Customers may request a full refund within 30 days.",
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "   ",
                "citation_ids": [refund["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert empty_span.passed is False
    assert "malformed_claim_span" in empty_span.issues


@pytest.mark.unit
@pytest.mark.parametrize(
    "unsupported_claim",
    [
        "Customers may request a refund for every product.",
        "All customers automatically receive a refund.",
        "Refunds are available without any conditions.",
        "Customers can request a refund through the mobile application.",
        "Refunds are available for every subscription.",
        "Customers receive unlimited support.",
        "The company provides free shipping.",
    ],
)
def test_unsupported_non_numeric_claims_rejected(unsupported_claim: str) -> None:
    refund = _ev("c1", "Customers may request a full refund within 30 days of purchase.")
    ev_map = {refund["citation_id"]: refund}
    res = verify_generated_response(
        response_text=unsupported_claim,
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=set(ev_map.keys()),
        material_claims=[
            {
                "claim": unsupported_claim,
                "response_span": unsupported_claim,
                "citation_ids": [refund["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert res.passed is False


@pytest.mark.unit
def test_mandatory_evidence_and_quarantined_citation_rejection() -> None:
    refund = _ev("c1", "Customers may request a full refund within 30 days.")
    ev_map = {refund["citation_id"]: refund}

    # Empty evidence map fails closed
    empty_ev = verify_generated_response(
        response_text="Customers may request a full refund within 30 days.",
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=set(),
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "citation_ids": [refund["citation_id"]],
            }
        ],
        evidence_by_citation={},
    )
    assert empty_ev.passed is False
    assert "missing_evidence_records" in empty_ev.issues

    # Quarantined citation rejected even if present
    q_ev = verify_generated_response(
        response_text="Customers may request a full refund within 30 days.",
        referenced_citation_ids=[refund["citation_id"]],
        available_citation_ids=set(ev_map.keys()),
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "Customers may request a full refund within 30 days.",
                "citation_ids": [refund["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
        quarantined_citation_ids={refund["citation_id"]},
    )
    assert q_ev.passed is False
    assert any("claim_cites_quarantined_evidence" in i for i in q_ev.issues)

    # Multiple citations where only one supports the claim fails closed
    sso = _ev("c2", "Configure SAML SSO in the security tab.")
    both_map = {refund["citation_id"]: refund, sso["citation_id"]: sso}
    mixed_cits = verify_generated_response(
        response_text="Customers may request a full refund within 30 days.",
        referenced_citation_ids=[refund["citation_id"], sso["citation_id"]],
        available_citation_ids=set(both_map.keys()),
        material_claims=[
            {
                "claim": "Customers may request a full refund within 30 days.",
                "response_span": "Customers may request a full refund within 30 days.",
                "citation_ids": [refund["citation_id"], sso["citation_id"]],
            }
        ],
        evidence_by_citation=both_map,
    )
    assert mixed_cits.passed is False
    assert "claim_not_grounded_in_cited_evidence" in mixed_cits.issues


class _BypassAttemptProvider:
    provider_id = "ollama"
    display_name = "Bypass Attempt Provider"
    locality = ProviderLocality.LOCAL
    capabilities = ProviderCapabilities(chat=True, embedding=False)

    @property
    def configured(self) -> bool:
        return True

    def health_check(self) -> ProviderHealth:
        return ProviderHealth(provider_id=self.provider_id, state=ProviderHealthState.HEALTHY)

    def discover_models(self) -> list[ModelDescriptor]:
        return []

    def chat(self, request: ChatRequest) -> ChatResponse:
        found = _CIT_RE.findall(request.messages[-1].content)
        content = json.dumps(
            {
                "response_text": (
                    "We provide free shipping and unlimited support to every customer."
                ),
                "language": "en",
                "referenced_citation_ids": found[:1],
                "material_claims": [],
            }
        )
        return ChatResponse(
            provider_id=self.provider_id,
            model=request.model,
            content=content,
            finish_reason="stop",
            usage=UsageMetadata(input_tokens=30, output_tokens=15, total_tokens=45),
            latency_ms=5.0,
        )


@pytest.mark.integration
def test_api_rejects_empty_claims_bypass_and_abstains(client: TestClient) -> None:
    owner = register_and_login(client, email="p411-owner@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P411 Org", slug="p411-org")
    org_id = str(org["id"])

    up = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=auth_headers(tok),
        files={
            "file": (
                "refund.md",
                b"# Refund Policy\n\nCustomers may request a full refund within 30 days.",
                "text/markdown",
            )
        },
    )
    assert up.status_code == 201

    client.app.state.provider_registry.register(  # type: ignore[attr-defined]
        _BypassAttemptProvider(),
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id="llama3.2",
                display_name="Llama 3.2",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.CHAT}),
            )
        ],
    )

    conv = client.post(
        f"/api/v1/organizations/{org_id}/conversations",
        headers=auth_headers(tok),
        json={"subject": "Coverage Bypass Check"},
    ).json()
    conv_id = str(conv["id"])

    resp = client.post(
        f"/api/v1/organizations/{org_id}/conversations/{conv_id}/messages",
        headers=auth_headers(tok),
        json={"message": "What is your refund policy?"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["execution"]["outcome"] == "abstained"
    assert "free shipping" not in body["assistant_message"]["content"].lower()
    assert "missing_claim_coverage" in body["execution"]["diagnostics_json"]["verification_issues"]
