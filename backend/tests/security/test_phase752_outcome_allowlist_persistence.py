"""Phase 7.5.2 regression tests: strict AgentOutcome allowlist at persistence boundary.

Tests both ``_validate_final_citations_atomically()`` and actual persisted DB records
written by ``SupportAgentService.handle_customer_message_with_handoff()``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.core.database import Base
from app.core.types import AgentOutcome, DataTransferPolicy, EvidenceOutcome
from app.modules.agent.models import AgentExecution, Conversation, ConversationMessage
from app.modules.agent.service import (
    SupportAgentService,
    _validate_final_citations_atomically,
)
from app.modules.auth.models import User
from app.modules.organizations.models import Organization

ORG_A = "org-a"


def _cit(cid: str = "cit-1", org_id: Any = ORG_A) -> dict[str, Any]:
    return {"citation_id": cid, "organization_id": org_id, "document_id": "d1"}


def _make_service_ctx() -> tuple[Any, Any, Organization, Conversation, User]:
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
            status="open",
        )
        session.add_all([org, user, conv])
        session.commit()
        session.refresh(org)
        session.refresh(user)
        session.refresh(conv)
    return engine, factory, org, conv, user


@pytest.mark.parametrize(
    "outcome",
    [
        AgentOutcome.CLARIFICATION.value,
        AgentOutcome.ABSTAINED.value,
        AgentOutcome.HANDOFF_RECOMMENDED.value,
        AgentOutcome.REFUSED.value,
    ],
)
def test_legitimate_no_citation_outcomes_accepted(outcome: str) -> None:
    ok, cits, issues = _validate_final_citations_atomically([], ORG_A, outcome=outcome)
    assert ok is True
    assert cits == []
    assert issues == []


def test_answered_with_valid_citations_accepted() -> None:
    ok, cits, issues = _validate_final_citations_atomically(
        [_cit("cit-1")], ORG_A, outcome=AgentOutcome.ANSWERED.value
    )
    assert ok is True
    assert len(cits) == 1
    assert issues == []


def test_answered_with_missing_citations_rejected() -> None:
    ok, cits, issues = _validate_final_citations_atomically(
        [], ORG_A, outcome=AgentOutcome.ANSWERED.value
    )
    assert ok is False
    assert cits == []
    assert "missing_final_citations" in issues


@pytest.mark.parametrize(
    ("bad_outcome", "citations"),
    [
        ("unknown_outcome", []),
        ("unknown_outcome", [_cit("cit-1")]),
        (AgentOutcome.FAILED.value, []),
        ("", []),
        ("   ", []),
        (None, []),
        (123, [_cit("cit-1")]),
        ("ANSWERED", [_cit("cit-1")]),
    ],
)
def test_invalid_or_unknown_outcome_fails_closed(bad_outcome: Any, citations: Any) -> None:
    ok, cits, issues = _validate_final_citations_atomically(citations, ORG_A, outcome=bad_outcome)
    assert ok is False
    assert cits == []
    assert "invalid_or_unknown_outcome" in issues


def test_service_persists_safe_abstention_for_invalid_outcome() -> None:
    engine, factory, org, conv, user = _make_service_ctx()
    try:

        class _WeirdOutcomeGraph:
            def invoke(self, _state: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                return {
                    "outcome": "totally_unknown_status",
                    "language": "en",
                    "intent": "refund",
                    "intent_confidence": 0.5,
                    "risk_decision": "normal",
                    "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
                    "prompt_injection_detected": False,
                    "handoff_recommended": False,
                    "final_response": "UNVERIFIED_RAW_LEAK_TEXT",
                    "final_citations": [_cit("cit-1")],
                    "verification_issues": [],
                    "step_count": 3,
                }

        svc = SupportAgentService(
            settings=get_settings(),
            retrieval_service=None,  # type: ignore[arg-type]
            router_service=None,  # type: ignore[arg-type]
        )
        with (
            factory() as session,
            patch(
                "app.modules.agent.service.build_support_agent_graph",
                return_value=_WeirdOutcomeGraph(),
            ),
        ):
            _cust, asst, execution, _handoff = svc.handle_customer_message_with_handoff(
                session,
                organization=org,
                conversation=conv,
                actor=user,
                message_text="Hello?",
            )
            persisted_msg = session.get(ConversationMessage, asst.id)
            persisted_exec = session.get(AgentExecution, execution.id)
            assert persisted_msg is not None
            assert persisted_exec is not None
            assert "UNVERIFIED_RAW_LEAK_TEXT" not in persisted_msg.content
            assert persisted_msg.citations_json == []
            assert persisted_exec.citations_json == []
            assert persisted_exec.outcome == AgentOutcome.ABSTAINED.value
            assert persisted_exec.handoff_recommended is True
            assert "invalid_or_unknown_outcome" in (persisted_exec.abstention_reason or "")
            assert "invalid_or_unknown_outcome" in (
                persisted_exec.diagnostics_json.get("verification_issues") or []
            )
    finally:
        engine.dispose()
