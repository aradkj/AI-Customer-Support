"""Phase 7.5.7 adversarial security tests: semantic reason-code allowlisting & ID contracts.

Exercises actual DB persistence via ``SupportAgentService.handle_customer_message_with_handoff()``
using regex-safe secret sentinels that would have bypassed syntax-only regex checks.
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
UUID_VER = "11111111-2222-4333-8444-555555555555"
UUID_CHUNK = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
UUID_DOC = "99999999-8888-4777-8666-555555555555"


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


@pytest.mark.parametrize(
    "sentinel",
    [
        "TOP_SECRET_SENTINEL_XYZ_7788",
        "CUSTOMER_PRIVATE_TOKEN_123456",
        "document_derived_text_without_spaces",
        "ARBITRARY_PREFIX:TOP_SECRET_VALUE",
        "x" * 60,
    ],
)
def test_regex_safe_secret_sentinels_cannot_persist_in_diagnostics(sentinel: str) -> None:
    msg, ex, audit = _run_state(
        {
            "outcome": AgentOutcome.CLARIFICATION.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": "Could you clarify your question?",
            "final_citations": [],
            "risk_reasons": [sentinel],
            "evidence_reasons": [sentinel],
            "verification_issues": [sentinel],
            "quarantined_chunks": [
                {
                    "chunk_id": sentinel,
                    "citation_id": sentinel,
                    "document_id": sentinel,
                    "reason": sentinel,
                    "pattern_count": 1,
                }
            ],
            "claim_verification_results": [
                {
                    "supported": True,
                    "citation_ids": [sentinel],
                    "issues": [sentinel],
                }
            ],
            "conflicts": [
                {
                    "attribute": sentinel,
                    "values": [sentinel],
                    "chunk_ids": [sentinel],
                }
            ],
        }
    )
    diag_str = json.dumps(ex.diagnostics_json)
    audit_str = json.dumps(audit.metadata_json)
    assert sentinel not in diag_str
    assert sentinel not in audit_str
    assert ex.diagnostics_json["risk_reasons"] == ["redacted_reason"]
    assert ex.diagnostics_json["evidence_reasons"] == ["redacted_reason"]
    assert ex.diagnostics_json["verification_issues"] == [
        "redacted_reason",
        "invalid_quarantine_identifier",
    ]
    assert msg.content == "Could you clarify your question?"


def test_known_codes_prefixed_codes_and_real_uuid_identifiers_preserved() -> None:
    cit_id = f"cit:{UUID_VER}:{UUID_CHUNK}"
    _msg, ex, _audit = _run_state(
        {
            "outcome": AgentOutcome.ABSTAINED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": "I do not have enough verified information.",
            "final_citations": [],
            "risk_reasons": ["explicit_human_agent_request"],
            "evidence_reasons": ["insufficient_supporting_evidence"],
            "verification_issues": [
                "uncovered_factual_unit:secret_doc_phrase_here",
                "fabricated_citation:TOP_SECRET_CITATION",
                "missing_claim_coverage",
            ],
            "quarantined_chunks": [
                {
                    "chunk_id": UUID_CHUNK,
                    "citation_id": cit_id,
                    "document_id": UUID_DOC,
                    "reason": "indirect_prompt_injection",
                    "pattern_count": 2,
                }
            ],
            "claim_verification_results": [
                {
                    "supported": False,
                    "citation_ids": [cit_id, "cit-refund-30"],
                    "issues": ["claim_not_grounded_in_cited_evidence"],
                }
            ],
        }
    )
    assert ex.diagnostics_json["risk_reasons"] == ["explicit_human_agent_request"]
    assert ex.diagnostics_json["evidence_reasons"] == ["insufficient_supporting_evidence"]
    assert ex.diagnostics_json["verification_issues"] == [
        "uncovered_factual_unit:redacted",
        "fabricated_citation:redacted",
        "missing_claim_coverage",
    ]
    assert "secret_doc_phrase_here" not in json.dumps(ex.diagnostics_json)
    assert "TOP_SECRET_CITATION" not in json.dumps(ex.diagnostics_json)
    q = ex.diagnostics_json["quarantined_chunks"][0]
    assert q["chunk_id"] == UUID_CHUNK
    assert q["citation_id"] == cit_id
    assert q["document_id"] == UUID_DOC
    assert q["reason"] == "indirect_prompt_injection"
    cr = ex.diagnostics_json["claim_verification_results"][0]
    assert cr["citation_ids"] == [cit_id]
