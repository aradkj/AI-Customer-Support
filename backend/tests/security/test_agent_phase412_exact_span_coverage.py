"""Phase 4.1.2 security regression tests for exact response span coverage & compound bypasses."""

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


def _ev(chunk_id: str, excerpt: str, *, active: bool = True) -> dict[str, Any]:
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
@pytest.mark.parametrize(
    ("case_id", "excerpt", "response_text", "covered_clause"),
    [
        (
            "case_a_audit_bypass",
            "Customers may request a refund within 30 days.",
            "Customers may request a refund within 30 days and free shipping is available.",
            "Customers may request a refund within 30 days",
        ),
        (
            "case_a2_non_guarantee_trailing_clause",
            "Customers may request a refund within 30 days.",
            "Customers may request a refund within 30 days and weekend phone support is included.",
            "Customers may request a refund within 30 days",
        ),
        (
            "case_b_but_conjunction",
            "Customers may request a refund within 30 days.",
            "Customers may request a refund within 30 days, "
            "but all subscriptions also include unlimited support.",
            "Customers may request a refund within 30 days",
        ),
        (
            "case_c_semicolon",
            "Customers may request a refund within 30 days.",
            "Customers may request a refund within 30 days; shipping is always free.",
            "Customers may request a refund within 30 days",
        ),
        (
            "case_d_persian_compound",
            "مشتریان می‌توانند ظرف ۳۰ روز درخواست بازگشت وجه دهند.",
            "مشتریان می‌توانند ظرف ۳۰ روز درخواست بازگشت وجه دهند و ارسال سفارش‌ها رایگان است.",
            "مشتریان می‌توانند ظرف ۳۰ روز درخواست بازگشت وجه دهند",
        ),
        (
            "case_e_conditions_qualifiers",
            "Refunds are available within 30 days for unused products.",
            "Refunds are available within 30 days for unused products, "
            "and all used products are also eligible.",
            "Refunds are available within 30 days for unused products",
        ),
        (
            "case_f_partial_bullet",
            "Customers may request a refund within 30 days.",
            "- Customers may request a refund within 30 days.\n"
            "- Every customer receives unlimited support.",
            "Customers may request a refund within 30 days.",
        ),
        (
            "case_g_parenthetical_fact",
            "Customers may request a refund within 30 days.",
            "Customers may request a refund within 30 days (including used items).",
            "Customers may request a refund within 30 days",
        ),
        (
            "case_h_only_second_clause_covered",
            "Weekend phone support is included.",
            "Express shipping takes one day and weekend phone support is included.",
            "weekend phone support is included",
        ),
    ],
)
def test_compound_and_partial_span_bypasses_fail_closed(
    case_id: str,
    excerpt: str,
    response_text: str,
    covered_clause: str,
) -> None:
    ev = _ev("c1", excerpt)
    ev_map = {ev["citation_id"]: ev}
    res = verify_generated_response(
        response_text=response_text,
        referenced_citation_ids=[ev["citation_id"]],
        available_citation_ids=set(ev_map.keys()),
        material_claims=[
            {
                "claim": covered_clause,
                "response_span": covered_clause,
                "citation_ids": [ev["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert res.passed is False, f"{case_id} should have failed closed"
    assert res.covered_unit_count < res.factual_unit_count or bool(res.issues)


@pytest.mark.unit
def test_mandatory_response_span_and_claim_text_consistency() -> None:
    ev = _ev("c1", "Customers may request a refund within 30 days.")
    ev_map = {ev["citation_id"]: ev}
    avail = set(ev_map.keys())

    # Missing response_span must fail closed (no silent fallback to claim)
    missing = verify_generated_response(
        response_text="Customers may request a refund within 30 days.",
        referenced_citation_ids=[ev["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a refund within 30 days.",
                "citation_ids": [ev["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert missing.passed is False
    assert "missing_claim_span" in missing.issues

    # Empty response_span must fail closed
    empty = verify_generated_response(
        response_text="Customers may request a refund within 30 days.",
        referenced_citation_ids=[ev["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a refund within 30 days.",
                "response_span": "",
                "citation_ids": [ev["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert empty.passed is False
    assert "malformed_claim_span" in empty.issues

    # Inconsistent claim text vs response_span must fail closed
    mismatch = verify_generated_response(
        response_text="Weekend phone support is included.",
        referenced_citation_ids=[ev["citation_id"]],
        available_citation_ids=avail,
        material_claims=[
            {
                "claim": "Customers may request a refund within 30 days.",
                "response_span": "Weekend phone support is included.",
                "citation_ids": [ev["citation_id"]],
            }
        ],
        evidence_by_citation=ev_map,
    )
    assert mismatch.passed is False
    assert "claim_text_span_mismatch" in mismatch.issues

    # Parenthetical statement splits cleanly as separate unit
    units = segment_response_units("Refunds take 30 days (including digital orders).")
    assert len(units) == 2


class _CompoundBypassProvider:
    provider_id = "ollama"
    display_name = "Compound Bypass Provider"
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
                    "Customers may request a refund within 30 days "
                    "and weekend phone support is included."
                ),
                "language": "en",
                "referenced_citation_ids": found[:1],
                "material_claims": [
                    {
                        "claim": "Customers may request a refund within 30 days.",
                        "response_span": "Customers may request a refund within 30 days",
                        "citation_ids": found[:1],
                    }
                ],
            }
        )
        return ChatResponse(
            provider_id=self.provider_id,
            model=request.model,
            content=content,
            finish_reason="stop",
            usage=UsageMetadata(input_tokens=30, output_tokens=20, total_tokens=50),
            latency_ms=5.0,
        )


@pytest.mark.integration
def test_api_abstains_on_compound_claim_bypass(client: TestClient) -> None:
    owner = register_and_login(client, email="p412-owner@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P412 Org", slug="p412-org")
    org_id = str(org["id"])

    up = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=auth_headers(tok),
        files={
            "file": (
                "refund.md",
                b"# Refund Policy\n\nCustomers may request a refund within 30 days.",
                "text/markdown",
            )
        },
    )
    assert up.status_code == 201

    client.app.state.provider_registry.register(  # type: ignore[attr-defined]
        _CompoundBypassProvider(),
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
        json={"subject": "Compound Bypass Check"},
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
    assert "weekend phone support" not in body["assistant_message"]["content"].lower()
    issues = body["execution"]["diagnostics_json"]["verification_issues"]
    assert any(i.startswith("uncovered_factual_unit:") for i in issues)
