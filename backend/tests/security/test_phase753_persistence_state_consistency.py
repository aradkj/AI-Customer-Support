"""Phase 7.5.3 regression tests: cross-record outcome-to-persistence state consistency.

Tests actual persisted DB records (``ConversationMessage``, ``AgentExecution``,
``Conversation`` status, ``AuditEvent``, and handoff ticket outcome) produced by
``SupportAgentService.handle_customer_message_with_handoff()``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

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


def _make_ctx() -> tuple[Any, Any, Organization, Conversation, User]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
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
    return engine, factory, org, conv, user


def _run_service(
    state: dict[str, Any], *, ticket_side_effect: Exception | None = None
) -> tuple[
    ConversationMessage,
    AgentExecution,
    Conversation,
    list[AuditEvent],
    dict[str, object],
]:
    engine, factory, org, conv, user = _make_ctx()
    try:

        class _StaticGraph:
            def invoke(self, _s: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                return dict(state)

        svc = SupportAgentService(
            settings=get_settings(),
            retrieval_service=None,  # type: ignore[arg-type]
            router_service=None,  # type: ignore[arg-type]
        )
        ticket_patch = patch(
            "app.modules.agent.service.TicketService.create_or_get_handoff_ticket",
            side_effect=ticket_side_effect,
        )
        with (
            factory() as session,
            patch(
                "app.modules.agent.service.build_support_agent_graph",
                return_value=_StaticGraph(),
            ),
        ):
            if ticket_side_effect is not None:
                with ticket_patch:
                    _cust, asst, execution, handoff = svc.handle_customer_message_with_handoff(
                        session,
                        organization=org,
                        conversation=conv,
                        actor=user,
                        message_text="Need help",
                    )
            else:
                _cust, asst, execution, handoff = svc.handle_customer_message_with_handoff(
                    session,
                    organization=org,
                    conversation=conv,
                    actor=user,
                    message_text="Need help",
                )
            msg = session.get(ConversationMessage, asst.id)
            ex = session.get(AgentExecution, execution.id)
            cv = session.get(Conversation, conv.id)
            audits = list(
                session.execute(
                    select(AuditEvent).where(AuditEvent.action == "agent.execution_completed")
                )
                .scalars()
                .all()
            )
            assert msg is not None and ex is not None and cv is not None
            return msg, ex, cv, audits, handoff
    finally:
        engine.dispose()


def test_answered_with_verification_failed_flag_converts_to_abstained() -> None:
    msg, ex, cv, audits, _handoff = _run_service(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": False,
            "verification_issues": [],
            "handoff_recommended": False,
            "final_response": "UNVERIFIED_ANSWER_LEAK",
            "final_citations": [_cit("cit-1")],
        }
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_ANSWER_LEAK" not in msg.content
    assert "verification_failed_flag" in ex.diagnostics_json["verification_issues"]
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audits[0].metadata_json["outcome"] == AgentOutcome.ABSTAINED.value


def test_answered_with_verification_issues_converts_to_abstained() -> None:
    msg, ex, _cv, _audits, _handoff = _run_service(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "fa",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": ["uncovered_factual_unit"],
            "handoff_recommended": False,
            "final_response": "UNVERIFIED_FA_LEAK",
            "final_citations": [_cit("cit-1")],
        }
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_FA_LEAK" not in msg.content
    assert "verification_issues_present" in ex.diagnostics_json["verification_issues"]


def test_handoff_recommended_syncs_conversation_status_even_if_flag_false() -> None:
    _msg, ex, cv, audits, handoff = _run_service(
        {
            "outcome": AgentOutcome.HANDOFF_RECOMMENDED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.CONTRADICTORY.value,
            "handoff_recommended": False,
            "final_response": "I have flagged this conversation for handoff review.",
            "final_citations": [],
        }
    )
    assert ex.outcome == AgentOutcome.HANDOFF_RECOMMENDED.value
    assert ex.handoff_recommended is True
    assert cv.handoff_recommended is True
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audits[0].metadata_json["handoff_recommended"] is True
    assert handoff["ticket_creation_status"] == "created"


def test_handoff_ticket_failure_reports_honest_failed_status() -> None:
    _msg, ex, _cv, _audits, handoff = _run_service(
        {
            "outcome": AgentOutcome.HANDOFF_RECOMMENDED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.CONTRADICTORY.value,
            "handoff_recommended": True,
            "final_response": "I have flagged this conversation for handoff review.",
            "final_citations": [],
        },
        ticket_side_effect=RuntimeError("ticket db failure"),
    )
    assert ex.outcome == AgentOutcome.HANDOFF_RECOMMENDED.value
    assert handoff["handoff_ticket_created"] is False
    assert handoff["ticket_creation_status"] == "failed"


def test_malformed_diagnostics_do_not_crash_persistence() -> None:
    _msg, ex, _cv, _audits, _handoff = _run_service(
        {
            "outcome": AgentOutcome.CLARIFICATION.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": "Could you clarify your question?",
            "final_citations": [],
            "verification_issues": 12345,
            "risk_reasons": "not-a-list",
            "evidence_reasons": None,
            "quarantined_chunks": "bad",
            "claim_verification_results": "bad",
            "conflicts": "bad",
            "step_timings_ms": "bad",
        }
    )
    assert ex.outcome == AgentOutcome.CLARIFICATION.value
    assert ex.diagnostics_json["verification_issues"] == [
        "malformed_verification_issues",
        "malformed_quarantine_state",
    ]
    assert ex.diagnostics_json["risk_reasons"] == []
    assert ex.diagnostics_json["evidence_reasons"] == []
    assert ex.diagnostics_json["quarantined_chunks"] == []
    assert ex.diagnostics_json["step_timings_ms"] == {}
