"""Phase 7.5.5 security tests: strict verifier attestation & recursive diagnostic sanitization.

Exercises actual DB persistence via ``SupportAgentService.handle_customer_message_with_handoff()``
covering missing/invalid ``verification_passed``, recursive diagnostic allowlists, privacy
sentinels, invalid numeric/string conversions, and cross-record integrity.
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
_MISSING = object()


def _cit(cid: str = "cit-1", org_id: Any = ORG_A) -> dict[str, Any]:
    return {"citation_id": cid, "organization_id": org_id, "document_id": "d1"}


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


@pytest.mark.parametrize(
    ("ver_passed", "expected_code"),
    [
        (_MISSING, "missing_or_invalid_verification_passed"),
        (None, "missing_or_invalid_verification_passed"),
        ("true", "missing_or_invalid_verification_passed"),
        (1, "missing_or_invalid_verification_passed"),
        (False, "verification_failed_flag"),
    ],
)
def test_answered_requires_exact_boolean_true_verification_passed(
    ver_passed: Any, expected_code: str
) -> None:
    state: dict[str, Any] = {
        "outcome": AgentOutcome.ANSWERED.value,
        "language": "en",
        "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
        "verification_issues": [],
        "final_response": "UNVERIFIED_ATTESTATION_LEAK",
        "final_citations": [_cit("cit-1")],
    }
    if ver_passed is not _MISSING:
        state["verification_passed"] = ver_passed
    msg, ex, cv, audit = _run_state(state)
    assert ex.outcome == AgentOutcome.ABSTAINED.value
    assert ex.handoff_recommended is True
    assert msg.citations_json == []
    assert ex.citations_json == []
    assert "UNVERIFIED_ATTESTATION_LEAK" not in msg.content
    assert expected_code in ex.diagnostics_json["verification_issues"]
    assert cv.status == ConversationStatus.HANDOFF_REQUESTED.value
    assert audit.metadata_json["outcome"] == AgentOutcome.ABSTAINED.value


def test_recursive_diagnostics_strip_nested_excerpts_and_unknown_keys() -> None:
    sentinel = "SECRET_EXCERPT_SENTINEL_998877"
    _msg, ex, _cv, audit = _run_state(
        {
            "outcome": AgentOutcome.CLARIFICATION.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": "Could you clarify your question?",
            "final_citations": [],
            "quarantined_chunks": [
                {
                    "chunk_id": "c1",
                    "citation_id": "cit-q1",
                    "document_id": "doc-1",
                    "reason": f"custom free-form {sentinel}",
                    "excerpt": sentinel,
                    "unknown_nested": {"raw": sentinel},
                    "pattern_count": 2,
                }
            ],
            "claim_verification_results": [
                {
                    "supported": True,
                    "citation_ids": ["cit-1"],
                    "issues": [],
                    "excerpt": sentinel,
                    "secret_blob": {"nested": sentinel},
                }
            ],
            "conflicts": [
                {
                    "attribute": "refund_days",
                    "values": ["14", "30"],
                    "chunk_ids": ["c1", "c2"],
                    "explanation": "Conflicting values.",
                    "excerpt": sentinel,
                    "raw_doc": {"body": sentinel},
                }
            ],
        }
    )
    assert sentinel not in str(ex.diagnostics_json)
    assert sentinel not in str(audit.metadata_json)
    q = ex.diagnostics_json["quarantined_chunks"][0]
    assert q["reason"] == "quarantined"
    assert set(q.keys()) <= {"chunk_id", "citation_id", "document_id", "reason", "pattern_count"}
    cr = ex.diagnostics_json["claim_verification_results"][0]
    assert "excerpt" not in cr and "secret_blob" not in cr
    cf = ex.diagnostics_json["conflicts"][0]
    assert "excerpt" not in cf and "raw_doc" not in cf


def test_invalid_numeric_string_and_non_json_values_do_not_crash_persistence() -> None:
    _msg, ex, _cv, _audit = _run_state(
        {
            "outcome": AgentOutcome.REFUSED.value,
            "language": 12345,
            "intent": ["list-not-str"],
            "intent_confidence": float("nan"),
            "risk_decision": None,
            "evidence_outcome": {"bad": "dict"},
            "provider_id": True,
            "model_id": "   ",
            "retrieved_evidence_count": 10**20,
            "step_count": -4,
            "step_timings_ms": {"ok": 2.5, "inf": float("inf"), "bool": True},
            "final_response": "I cannot process that request.",
            "final_citations": [],
        }
    )
    assert ex.outcome == AgentOutcome.REFUSED.value
    assert ex.language == "en"
    assert ex.intent == "unknown"
    assert ex.intent_confidence == 0.0
    assert ex.risk_decision == "normal"
    assert ex.evidence_outcome == "insufficient"
    assert ex.provider_id is None
    assert ex.model_id is None
    assert ex.diagnostics_json["retrieved_evidence_count"] == 0
    assert ex.step_count == 0
    assert ex.diagnostics_json["step_timings_ms"] == {"ok": 2.5}
