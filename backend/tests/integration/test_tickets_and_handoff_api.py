"""End-to-end integration tests for ticketing, lifecycle, notes, escalation & AI handoff."""

import json
import re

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
from tests.conftest import auth_headers, create_org, register_and_login

_CIT_RE = re.compile(r'citation_id="(cit:[^"]+)"')


class _GroundedRefundProvider:
    provider_id = "ollama"
    display_name = "Grounded Refund Test Provider"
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
        cids = found[:1]
        text = "Customers may request a full refund within 30 days."
        content = json.dumps(
            {
                "response_text": text,
                "language": "en",
                "referenced_citation_ids": cids,
                "material_claims": [{"claim": text, "response_span": text, "citation_ids": cids}],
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


def _invite_and_accept(
    client: TestClient,
    *,
    owner_token: str,
    org_id: str,
    email: str,
    role: str,
) -> tuple[str, str]:
    user = register_and_login(client, email=email)
    tok = str(user["access_token"])
    uid = str(user["user"]["id"])
    inv = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth_headers(owner_token),
        json={"email": email, "role": role},
    )
    assert inv.status_code == 201, inv.text
    raw_token = str(inv.json()["invitation_token"])
    acc = client.post(
        "/api/v1/invitations/accept",
        headers=auth_headers(tok),
        json={"token": raw_token},
    )
    assert acc.status_code == 200, acc.text
    return tok, uid


@pytest.mark.integration
def test_end_to_end_ai_handoff_idempotency_assignment_notes_escalation_and_lifecycle(
    client: TestClient,
) -> None:
    owner = register_and_login(client, email="t5-owner@example.com")
    owner_tok = str(owner["access_token"])
    org = create_org(client, token=owner_tok, name="Ticketing Org", slug="ticketing-org")
    org_id = str(org["id"])

    agent_tok, agent_id = _invite_and_accept(
        client,
        owner_token=owner_tok,
        org_id=org_id,
        email="t5-agent@example.com",
        role="support_agent",
    )
    cust_tok, _cust_id = _invite_and_accept(
        client,
        owner_token=owner_tok,
        org_id=org_id,
        email="t5-customer@example.com",
        role="viewer",
    )

    # Seed policy doc & healthy provider
    up = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=auth_headers(owner_tok),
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
        _GroundedRefundProvider(),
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

    # Scenario A: Normal AI resolution -> NO ticket created
    conv_a = client.post(
        f"/api/v1/organizations/{org_id}/conversations",
        headers=auth_headers(cust_tok),
        json={"subject": "Refund Info"},
    ).json()
    ra = client.post(
        f"/api/v1/organizations/{org_id}/conversations/{conv_a['id']}/messages",
        headers=auth_headers(cust_tok),
        json={"message": "What is your refund policy?"},
    )
    assert ra.status_code == 201
    assert ra.json()["execution"]["outcome"] == "answered"
    assert ra.json()["handoff_ticket_id"] is None

    # Scenario B: Insufficient evidence -> real ticket created
    conv_b = client.post(
        f"/api/v1/organizations/{org_id}/conversations",
        headers=auth_headers(cust_tok),
        json={"subject": "Mars Warranty"},
    ).json()
    rb1 = client.post(
        f"/api/v1/organizations/{org_id}/conversations/{conv_b['id']}/messages",
        headers=auth_headers(cust_tok),
        json={"message": "What is the warp drive fuel mileage on Saturn?"},
    )
    assert rb1.status_code == 201
    b1 = rb1.json()
    assert b1["execution"]["outcome"] == "abstained"
    assert b1["handoff_ticket_created"] is True
    assert b1["ticket_creation_status"] == "created"
    ticket_id = str(b1["handoff_ticket_id"])
    assert ticket_id

    # Scenario H: Repeated handoff on same conversation reuses active ticket (idempotent)
    rb2 = client.post(
        f"/api/v1/organizations/{org_id}/conversations/{conv_b['id']}/messages",
        headers=auth_headers(cust_tok),
        json={"message": "Please let me talk to a human agent right now"},
    )
    assert rb2.status_code == 201
    b2 = rb2.json()
    assert b2["handoff_ticket_id"] == ticket_id
    assert b2["handoff_ticket_created"] is False
    assert b2["ticket_creation_status"] == "reused"
    assert "notified" not in b2["assistant_message"]["content"].lower()

    # Scenario E: Assignment by supervisor/owner + optimistic concurrency check
    t_get = client.get(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}",
        headers=auth_headers(owner_tok),
    ).json()
    ver = t_get["version"]
    assign_ok = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/assign",
        headers=auth_headers(owner_tok),
        json={"assignee_user_id": agent_id, "reason": "Queue triage", "expected_version": ver},
    )
    assert assign_ok.status_code == 200
    assert assign_ok.json()["status"] == "assigned"
    assert assign_ok.json()["assigned_to_user_id"] == agent_id
    assert assign_ok.json()["first_assigned_at"] is not None

    # Stale version rejected with 409
    stale = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/assign",
        headers=auth_headers(owner_tok),
        json={"assignee_user_id": agent_id, "expected_version": ver},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "ticket_version_conflict"

    # Scenario F: Internal note stays private from customer & AI conversation history
    note = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/internal-notes",
        headers=auth_headers(agent_tok),
        json={"content": "PRIVATE_OPERATOR_NOTE_XYZ"},
    )
    assert note.status_code == 201
    cust_msgs = client.get(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/messages",
        headers=auth_headers(cust_tok),
    ).json()
    assert all("PRIVATE_OPERATOR_NOTE_XYZ" not in m["content"] for m in cust_msgs)
    conv_msgs = client.get(
        f"/api/v1/organizations/{org_id}/conversations/{conv_b['id']}/messages",
        headers=auth_headers(cust_tok),
    ).json()
    assert all("PRIVATE_OPERATOR_NOTE_XYZ" not in m["content"] for m in conv_msgs)

    # Operator sees internal note in full history
    hist = client.get(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/history",
        headers=auth_headers(agent_tok),
    ).json()
    assert any("PRIVATE_OPERATOR_NOTE_XYZ" in m["content"] for m in hist["messages"])

    # Scenario G: Customer-visible operator reply appears in both ticket and conversation
    reply = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/reply",
        headers=auth_headers(agent_tok),
        json={"content": "Hello, I am reviewing your request now."},
    )
    assert reply.status_code == 201
    conv_msgs_after = client.get(
        f"/api/v1/organizations/{org_id}/conversations/{conv_b['id']}/messages",
        headers=auth_headers(cust_tok),
    ).json()
    assert any("reviewing your request" in m["content"] for m in conv_msgs_after)

    # Idempotent escalation
    e1 = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/escalate",
        headers=auth_headers(agent_tok),
        json={"reason": "Needs legal check", "new_priority": "urgent", "idempotency_key": "esc-1"},
    )
    assert e1.status_code == 200
    assert e1.json()["priority"] == "urgent"
    e2 = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/escalate",
        headers=auth_headers(agent_tok),
        json={"reason": "Needs legal check", "new_priority": "urgent", "idempotency_key": "esc-1"},
    )
    assert e2.status_code == 200
    hist_esc = client.get(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/history",
        headers=auth_headers(agent_tok),
    ).json()
    assert len(hist_esc["escalations"]) == 1

    # Scenario I: Resolve -> Close -> Reject update on closed -> Reopen
    res = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/resolve",
        headers=auth_headers(agent_tok),
        json={"reason": "Answered customer question"},
    )
    assert res.status_code == 200
    assert res.json()["resolved_at"] is not None

    cls = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/close",
        headers=auth_headers(agent_tok),
        json={"reason": "Confirmed complete"},
    )
    assert cls.status_code == 200
    assert cls.json()["closed_at"] is not None

    # Closed ticket rejects normal priority edit & invalid transition
    assert (
        client.patch(
            f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/priority",
            headers=auth_headers(agent_tok),
            json={"priority": "low"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/status",
            headers=auth_headers(agent_tok),
            json={"status": "in_progress"},
        ).status_code
        == 409
    )

    # Customer explicitly reopens closed ticket
    reopen = client.post(
        f"/api/v1/organizations/{org_id}/tickets/{ticket_id}/reopen",
        headers=auth_headers(cust_tok),
        json={"reason": "Need follow-up help"},
    )
    assert reopen.status_code == 200
    assert reopen.json()["status"] == "open"
    assert reopen.json()["reopen_count"] == 1
