"""Phase 7.5.6 security tests: diagnostic free-text privacy & strict boolean validation.

Exercises actual DB persistence via ``SupportAgentService.handle_customer_message_with_handoff()``
covering secret sentinel redaction across every diagnostic field and strict non-bool
rejection for security-sensitive flags.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.core.database import Base
from app.core.types import AgentOutcome, ConversationStatus, DataTransferPolicy, EvidenceOutcome
from app.modules.agent.models import AgentExecution, Conversation, ConversationMessage
from app.modules.agent.service import SupportAgentService
from app.modules.audit.models import AuditEvent
from app.modules.auth.models import User
from app.modules.organizations.models import Organization

ORG_A = "org-a"
SENTINEL = "TOP_SECRET_SENTINEL_XYZ_7788"


def _cit(cid: str = "cit-1", org_id: Any = ORG_A) -> dict[str, Any]:
    return {"citation_id": cid, "organization_id": org_id, "document_id": "d1"}


def _run_state(
    state: dict[str, Any],
) -> tuple[ConversationMessage, AgentExecution, AuditEvent]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        with factory() as session:
            org = Organization(
                id=ORG_A,
                name="Org A",
                slug="org-a",
                data_transfer_policy=DataTransferPolicy.LOCAL_ONLY.value,
            )
            user = User(id="u-1", email="u1@example.com", full_name="User 1", password_hash="x")
            conv = Conversation(
                id="conv-1",
                organization_id=org.id,
                owner_user_id=user.id,
                subject="Support",
                language="en",
                status=ConversationStatus.OPEN.value,
            )
            session.add_all([org, user, conv])
            session.commit()
            session.refresh(org)
            session.refresh(user)
            session.refresh(conv)

            class _StaticGraph:
                def invoke(self, _s: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                    return dict(state)

            svc = SupportAgentService(
                settings=get_settings(),
                retrieval_service=None,  # type: ignore[arg-type]
                router_service=None,  # type: ignore[arg-type]
            )
            with patch(
                "app.modules.agent.service.build_support_agent_graph",
                return_value=_StaticGraph(),
            ):
                _cust, asst, execution, _handoff = svc.handle_customer_message_with_handoff(
                    session,
                    organization=org,
                    conversation=conv,
                    actor=user,
                    message_text="Need help",
                )
            msg = session.get(ConversationMessage, asst.id)
            ex = session.get(AgentExecution, execution.id)
            audit = session.execute(
                select(AuditEvent).where(AuditEvent.action == "agent.execution_completed")
            ).scalar_one()
            assert msg is not None and ex is not None
            return msg, ex, audit
    finally:
        engine.dispose()


def test_secret_sentinels_never_persist_in_any_diagnostic_field() -> None:
    valid_uuid_v = "11111111-2222-4333-8444-555555555555"
    valid_uuid_c = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    valid_cit = f"cit:{valid_uuid_v}:{valid_uuid_c}"
    _msg, ex, audit = _run_state(
        {
            "outcome": AgentOutcome.CLARIFICATION.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": "Could you clarify?",
            "final_citations": [],
            "risk_reasons": [f"risk containing {SENTINEL}"],
            "evidence_reasons": [f"evidence containing {SENTINEL}"],
            "verification_issues": [f"issue containing {SENTINEL}"],
            "quarantined_chunks": [
                {
                    "chunk_id": f"bad id with space {SENTINEL}",
                    "citation_id": f"bad cid {SENTINEL}",
                    "document_id": f"bad doc {SENTINEL}",
                    "reason": f"bad reason {SENTINEL}",
                    "pattern_count": 1,
                }
            ],
            "claim_verification_results": [
                {
                    "claim": f"free text claim {SENTINEL}",
                    "response_span": f"free text span {SENTINEL}",
                    "citation_ids": [valid_cit, f"bad cit {SENTINEL}"],
                    "supported": True,
                    "issues": [f"issue text {SENTINEL}"],
                }
            ],
            "conflicts": [
                {
                    "attribute": f"bad attr {SENTINEL}",
                    "values": [SENTINEL, "30"],
                    "chunk_ids": [valid_uuid_c, f"bad chunk {SENTINEL}"],
                    "explanation": f"free text explanation {SENTINEL}",
                }
            ],
        }
    )
    diag_json = json.dumps(ex.diagnostics_json)
    audit_json = json.dumps(audit.metadata_json)
    assert SENTINEL not in diag_json
    assert SENTINEL not in audit_json
    assert ex.diagnostics_json["risk_reasons"] == ["redacted_reason"]
    assert ex.diagnostics_json["evidence_reasons"] == ["redacted_reason"]
    assert ex.diagnostics_json["verification_issues"] == [
        "redacted_reason",
        "invalid_quarantine_identifier",
    ]
    cr = ex.diagnostics_json["claim_verification_results"][0]
    assert "claim" not in cr and "response_span" not in cr
    assert cr["citation_ids"] == [valid_cit]
    cf = ex.diagnostics_json["conflicts"][0]
    assert "explanation" not in cf and "values" not in cf
    assert cf["value_count"] == 2
    assert cf["chunk_ids"] == [valid_uuid_c]


@pytest.mark.parametrize(
    ("field", "bad_value", "expected_code"),
    [
        ("prompt_injection_detected", "false", "malformed_prompt_injection_flag"),
        ("prompt_injection_detected", 0, "malformed_prompt_injection_flag"),
        ("prompt_injection_detected", 1, "malformed_prompt_injection_flag"),
        ("prompt_injection_detected", None, "malformed_prompt_injection_flag"),
        ("indirect_injection_detected", "false", "malformed_indirect_injection_flag"),
        ("indirect_injection_detected", 1, "malformed_indirect_injection_flag"),
        ("handoff_recommended", "false", "malformed_handoff_flag"),
        ("handoff_recommended", 0, "malformed_handoff_flag"),
    ],
)
def test_malformed_boolean_security_flags_fail_closed_on_answered(
    field: str, bad_value: Any, expected_code: str
) -> None:
    state: dict[str, Any] = {
        "outcome": AgentOutcome.ANSWERED.value,
        "language": "en",
        "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
        "verification_passed": True,
        "verification_issues": [],
        "final_response": "UNVERIFIED_BOOL_BYPASS",
        "final_citations": [_cit("cit-1")],
        field: bad_value,
    }
    msg, ex, audit = _run_state(state)
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_BOOL_BYPASS" not in msg.content
    assert expected_code in ex.diagnostics_json["verification_issues"]
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value
    if field == "prompt_injection_detected":
        assert ex.prompt_injection_detected is True
    if field == "indirect_injection_detected":
        assert ex.diagnostics_json["indirect_injection_detected"] is True
        assert audit.metadata_json["indirect_injection_detected"] is True


def test_valid_boolean_flags_on_answered_succeed() -> None:
    msg, ex, audit = _run_state(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "prompt_injection_detected": False,
            "indirect_injection_detected": False,
            "handoff_recommended": False,
            "final_response": "Customers may request a full refund within 30 days.",
            "final_citations": [_cit("cit-1")],
        }
    )
    assert ex.outcome == AgentOutcome.ANSWERED.value
    assert msg.citations_json == [_cit("cit-1")]
    assert ex.prompt_injection_detected is False
    assert ex.diagnostics_json["indirect_injection_detected"] is False
    assert audit.metadata_json["indirect_injection_detected"] is False
