"""Phase 7.5.9 security tests: cross-field identifier coherence & citation-to-record binding.

Exercises actual DB persistence via ``SupportAgentService.handle_customer_message_with_handoff()``
covering quarantine citation/chunk coherence, final citation version/chunk binding,
quarantined citation rejection in ANSWERED, and deduplication inside claim/conflict records.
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
UUID_VER_1 = "11111111-2222-4333-8444-555555555555"
UUID_VER_2 = "22222222-3333-4444-8555-666666666666"
UUID_CHUNK_1 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
UUID_CHUNK_2 = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
UUID_DOC_1 = "99999999-8888-4777-8666-555555555555"
CIT_1 = f"cit:{UUID_VER_1}:{UUID_CHUNK_1}"


def _run_state(
    state: dict[str, Any],
) -> tuple[ConversationMessage, AgentExecution, Conversation, AuditEvent]:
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
            cv = session.get(Conversation, conv.id)
            audit = session.execute(
                select(AuditEvent).where(AuditEvent.action == "agent.execution_completed")
            ).scalar_one()
            assert msg is not None and ex is not None and cv is not None
            return msg, ex, cv, audit
    finally:
        engine.dispose()


def test_quarantine_mismatched_citation_and_chunk_id_dropped() -> None:
    _msg, ex, _cv, audit = _run_state(
        {
            "outcome": AgentOutcome.ABSTAINED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": "Abstained safely.",
            "final_citations": [],
            "quarantined_chunks": [
                # Coherent entry -> preserved
                {
                    "chunk_id": UUID_CHUNK_1,
                    "document_id": UUID_DOC_1,
                    "citation_id": CIT_1,
                    "reason": "indirect_prompt_injection",
                },
                # Contradictory entry (citation embeds CHUNK_1, chunk_id claims CHUNK_2) -> dropped!
                {
                    "chunk_id": UUID_CHUNK_2,
                    "document_id": UUID_DOC_1,
                    "citation_id": CIT_1,
                    "reason": "indirect_prompt_injection",
                },
            ],
        }
    )
    qs = ex.diagnostics_json["quarantined_chunks"]
    assert len(qs) == 1
    assert qs[0]["chunk_id"] == UUID_CHUNK_1
    assert qs[0]["citation_id"] == CIT_1
    assert audit.metadata_json["quarantined_chunk_count"] == 1


def test_answered_with_mismatched_final_citation_components_fails_closed() -> None:
    msg, ex, cv, audit = _run_state(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "UNVERIFIED_COMPONENT_MISMATCH",
            "final_citations": [
                {
                    "citation_id": CIT_1,
                    "organization_id": ORG_A,
                    "version_id": UUID_VER_2,  # Mismatches UUID_VER_1 inside CIT_1!
                    "chunk_id": UUID_CHUNK_1,
                }
            ],
            "quarantined_chunks": [],
        }
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_COMPONENT_MISMATCH" not in msg.content
    assert "inconsistent_final_citation_components" in ex.diagnostics_json["verification_issues"]
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value


def test_answered_citing_quarantined_chunk_fails_closed() -> None:
    msg, ex, cv, audit = _run_state(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "UNVERIFIED_QUARANTINED_LEAK",
            "final_citations": [
                {
                    "citation_id": CIT_1,
                    "organization_id": ORG_A,
                    "version_id": UUID_VER_1,
                    "chunk_id": UUID_CHUNK_1,
                }
            ],
            "quarantined_chunks": [
                {
                    "chunk_id": UUID_CHUNK_1,
                    "document_id": UUID_DOC_1,
                    "citation_id": CIT_1,
                    "reason": "indirect_prompt_injection",
                }
            ],
        }
    )
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_QUARANTINED_LEAK" not in msg.content
    assert "quarantined_citation_in_final_answer" in ex.diagnostics_json["verification_issues"]
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value


def test_coherent_answered_and_deduped_claim_conflict_ids_preserved() -> None:
    msg, ex, _cv, audit = _run_state(
        {
            "outcome": AgentOutcome.ANSWERED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
            "verification_passed": True,
            "verification_issues": [],
            "final_response": "Customers may request a full refund within 30 days.",
            "final_citations": [
                {
                    "citation_id": CIT_1,
                    "organization_id": ORG_A,
                    "version_id": UUID_VER_1,
                    "chunk_id": UUID_CHUNK_1,
                }
            ],
            "quarantined_chunks": [],
            "claim_verification_results": [
                {"supported": True, "citation_ids": [CIT_1, CIT_1], "issues": []}
            ],
            "conflicts": [
                {
                    "attribute": "refund_days",
                    "chunk_ids": [UUID_CHUNK_1, UUID_CHUNK_1],
                    "values": ["14", "30"],
                }
            ],
        }
    )
    assert ex.outcome == AgentOutcome.ANSWERED.value
    assert len(msg.citations_json) == 1
    assert ex.citations_json == msg.citations_json
    assert ex.diagnostics_json["claim_verification_results"][0]["citation_ids"] == [CIT_1]
    assert ex.diagnostics_json["conflicts"][0]["chunk_ids"] == [UUID_CHUNK_1]
    assert audit.metadata_json["outcome"] == AgentOutcome.ANSWERED.value
