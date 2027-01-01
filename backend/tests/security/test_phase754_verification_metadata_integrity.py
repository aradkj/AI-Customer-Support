"""Phase 7.5.4 security tests: strict verification metadata, diagnostic shape & audit safety.

Exercises actual DB persistence via ``SupportAgentService.handle_customer_message_with_handoff()``
and verifies ``ConversationMessage``, ``AgentExecution``, and ``AuditEvent`` consistency.
"""

from __future__ import annotations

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


def _cit(cid: str = "cit-1", org_id: Any = ORG_A) -> dict[str, Any]:
    return {"citation_id": cid, "organization_id": org_id, "document_id": "d1"}


def _run_state(state: dict[str, Any]) -> tuple[ConversationMessage, AgentExecution, AuditEvent]:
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


def test_answered_with_empty_verification_issues_succeeds() -> None:
    msg, ex, audit = _run_state(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "Customers may request a full refund within 30 days.",
            "final_citations": [_cit("cit-1")],
            "quarantined_chunks": [],
        }
    )
    assert ex.outcome == AgentOutcome.ANSWERED.value
    assert msg.citations_json == [_cit("cit-1")]
    assert ex.citations_json == [_cit("cit-1")]
    assert audit.metadata_json["outcome"] == AgentOutcome.ANSWERED.value
    assert audit.metadata_json["quarantined_chunk_count"] == 0


@pytest.mark.parametrize(
    ("bad_issues", "expected_code"),
    [
        ([123], "invalid_verification_issue_entry"),
        ([None], "invalid_verification_issue_entry"),
        (["   "], "invalid_verification_issue_entry"),
        ("unexpected string", "malformed_verification_issues"),
        (None, "malformed_verification_issues"),
        (["uncovered_factual_unit"], "verification_issues_present"),
    ],
)
def test_answered_with_malformed_or_present_verification_issues_fails_closed(
    bad_issues: Any, expected_code: str
) -> None:
    msg, ex, audit = _run_state(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": bad_issues,
            "final_response": "UNVERIFIED_CONTENT_MUST_NOT_PERSIST",
            "final_citations": [_cit("cit-1")],
            "quarantined_chunks": [],
        }
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_CONTENT_MUST_NOT_PERSIST" not in msg.content
    assert expected_code in ex.diagnostics_json["verification_issues"]
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value


@pytest.mark.parametrize(
    "bad_quarantine",
    [
        42,
        "corrupt-string",
        {"chunk_id": "c1"},
        ["bad", 123, None, {"chunk_id": "c1", "excerpt": "SECRET_DOC_LEAK", "reason": "inj"}],
    ],
)
def test_malformed_quarantined_chunks_cannot_crash_audit_or_leak_excerpt(
    bad_quarantine: Any,
) -> None:
    _msg, ex, audit = _run_state(
        {
            "outcome": AgentOutcome.CLARIFICATION.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": "Could you clarify?",
            "final_citations": [],
            "quarantined_chunks": bad_quarantine,
        }
    )
    assert ex.outcome == AgentOutcome.CLARIFICATION.value
    assert "SECRET_DOC_LEAK" not in str(ex.diagnostics_json)
    assert audit.metadata_json["quarantined_chunk_count"] == len(
        ex.diagnostics_json["quarantined_chunks"]
    )


def test_malformed_timings_and_counts_do_not_crash_persistence() -> None:
    _msg, ex, _audit = _run_state(
        {
            "outcome": AgentOutcome.REFUSED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.VERIFICATION_FAILED.value,
            "final_response": "I cannot process that request.",
            "final_citations": [],
            "step_timings_ms": {"ok": 1.234, "bad_str": "fast", "neg": -5, "nan": float("nan")},
            "retrieved_evidence_count": "not-an-int",
            "step_count": True,
        }
    )
    assert ex.outcome == AgentOutcome.REFUSED.value
    assert ex.diagnostics_json["step_timings_ms"] == {"ok": 1.23}
    assert ex.diagnostics_json["retrieved_evidence_count"] == 0
    assert ex.step_count == 0
