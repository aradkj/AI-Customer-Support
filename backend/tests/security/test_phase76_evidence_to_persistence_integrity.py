"""Comprehensive Evidence-to-Persistence Integrity regression & integration suite.

Exercises actual DB persistence via ``SupportAgentService.handle_customer_message_with_handoff()``
covering:
- Embedded chunk UUID extraction from ``citation_id``-only quarantine entries
- Same chunk UUID cited under a different version citation
- Explicit ``chunk_id``-only quarantine entries
- Coherent vs contradictory quarantine entries
- Malformed/duplicate/multiple quarantine records
- Optional/missing identifier fields on final citations
- Cross-record consistency across ``ConversationMessage``, ``AgentExecution``,
  ``Conversation``, ``AuditEvent``, and handoff ticket status
- Ticket creation failure rollback and honest failure reporting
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
from app.modules.agent.service import SupportAgentService, _collect_quarantine_identities
from app.modules.audit.models import AuditEvent
from app.modules.auth.models import User
from app.modules.organizations.models import Organization

ORG_A = "org-a"
UUID_VER_1 = "11111111-2222-4333-8444-555555555555"
UUID_VER_2 = "22222222-3333-4444-8555-666666666666"
UUID_CHUNK_1 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
UUID_CHUNK_2 = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
UUID_DOC_1 = "99999999-8888-4777-8666-555555555555"
CIT_V1_C1 = f"cit:{UUID_VER_1}:{UUID_CHUNK_1}"
CIT_V2_C1 = f"cit:{UUID_VER_2}:{UUID_CHUNK_1}"
CIT_V1_C2 = f"cit:{UUID_VER_1}:{UUID_CHUNK_2}"


def _run_service(
    state: dict[str, Any], *, ticket_side_effect: Exception | None = None
) -> tuple[ConversationMessage, AgentExecution, Conversation, AuditEvent, dict[str, object]]:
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
                if ticket_side_effect is not None:
                    with patch(
                        "app.modules.agent.service.TicketService.create_or_get_handoff_ticket",
                        side_effect=ticket_side_effect,
                    ):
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
            audit = session.execute(
                select(AuditEvent).where(AuditEvent.action == "agent.execution_completed")
            ).scalar_one()
            assert msg is not None and ex is not None and cv is not None
            return msg, ex, cv, audit, handoff
    finally:
        engine.dispose()


def test_citation_id_only_quarantine_blocks_same_chunk_under_different_version() -> None:
    """Critical regression: citation_id-only quarantine MUST block chunk UUID across versions."""
    msg, ex, cv, audit, _handoff = _run_service(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "UNVERIFIED_CROSS_VERSION_QUARANTINE_LEAK",
            "final_citations": [
                {
                    "citation_id": CIT_V2_C1,
                    "organization_id": ORG_A,
                    "version_id": UUID_VER_2,
                    "chunk_id": UUID_CHUNK_1,
                }
            ],
            "quarantined_chunks": [
                # ONLY citation_id is supplied (no explicit chunk_id)!
                {"citation_id": CIT_V1_C1, "reason": "indirect_prompt_injection"}
            ],
        }
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_CROSS_VERSION_QUARANTINE_LEAK" not in msg.content
    assert "quarantined_citation_in_final_answer" in ex.diagnostics_json["verification_issues"]
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value


def test_chunk_id_only_quarantine_blocks_final_citation_without_chunk_id_field() -> None:
    msg, ex, cv, audit, _handoff = _run_service(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "fa",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "UNVERIFIED_FA_QUARANTINED",
            "final_citations": [
                # Final citation omits optional chunk_id; embedded chunk UUID matches quarantine!
                {"citation_id": CIT_V2_C1, "organization_id": ORG_A}
            ],
            "quarantined_chunks": [
                {"chunk_id": UUID_CHUNK_1, "reason": "indirect_prompt_injection"}
            ],
        }
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_FA_QUARANTINED" not in msg.content
    assert "quarantined_citation_in_final_answer" in ex.diagnostics_json["verification_issues"]
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value


@pytest.mark.parametrize(
    ("bad_quarantine", "expected_code"),
    [
        (None, "malformed_quarantine_state"),
        ("corrupt", "malformed_quarantine_state"),
        (["not-a-dict"], "malformed_quarantine_entry"),
        (
            [{"citation_id": CIT_V1_C1, "chunk_id": UUID_CHUNK_2, "reason": "quarantined"}],
            "inconsistent_quarantine_citation_chunk",
        ),
        (
            [{"chunk_id": "not-a-uuid", "reason": "quarantined"}],
            "invalid_quarantine_identifier",
        ),
    ],
)
def test_contradictory_or_malformed_quarantine_fails_closed_on_answered(
    bad_quarantine: Any, expected_code: str
) -> None:
    msg, ex, cv, audit, _handoff = _run_service(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "UNVERIFIED_BAD_QUARANTINE",
            "final_citations": [{"citation_id": CIT_V1_C2, "organization_id": ORG_A}],
            "quarantined_chunks": bad_quarantine,
        }
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_BAD_QUARANTINE" not in msg.content
    assert expected_code in ex.diagnostics_json["verification_issues"]
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value


def test_collect_quarantine_identities_deduplicates_and_extracts_embedded_chunks() -> None:
    entries, q_cids, q_chunks, q_errors = _collect_quarantine_identities(
        [
            {"citation_id": CIT_V1_C1, "reason": "indirect_prompt_injection"},
            {"citation_id": CIT_V1_C1, "reason": "indirect_prompt_injection"},
            {"chunk_id": UUID_CHUNK_2, "reason": "quarantined"},
        ],
        field_present=True,
    )
    assert q_errors == []
    assert len(entries) == 2
    assert q_cids == {CIT_V1_C1}
    assert q_chunks == {UUID_CHUNK_1, UUID_CHUNK_2}


def test_multiple_quarantine_records_allow_unrelated_eligible_citation() -> None:
    msg, ex, _cv, audit, _handoff = _run_service(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "Standard shipping takes 5 business days.",
            "final_citations": [
                {
                    "citation_id": CIT_V1_C2,
                    "organization_id": ORG_A,
                    "version_id": UUID_VER_1,
                    "chunk_id": UUID_CHUNK_2,
                }
            ],
            "quarantined_chunks": [
                {"citation_id": CIT_V1_C1, "reason": "indirect_prompt_injection"},
            ],
        }
    )
    assert ex.outcome == AgentOutcome.ANSWERED.value
    assert len(msg.citations_json) == 1
    assert msg.citations_json == ex.citations_json
    assert audit.metadata_json["outcome"] == AgentOutcome.ANSWERED.value
    assert audit.metadata_json["quarantined_chunk_count"] == 1


def test_quarantined_answer_conversion_with_ticket_failure_remains_honest() -> None:
    msg, ex, cv, audit, handoff = _run_service(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "UNVERIFIED_TICKET_FAIL",
            "final_citations": [{"citation_id": CIT_V2_C1, "organization_id": ORG_A}],
            "quarantined_chunks": [
                {"citation_id": CIT_V1_C1, "reason": "indirect_prompt_injection"}
            ],
        },
        ticket_side_effect=RuntimeError("ticket service down"),
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value
    assert handoff["ticket_creation_status"] == "failed"
    assert handoff["handoff_ticket_created"] is False
