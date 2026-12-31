"""Phase 7.5.1 regression tests: atomic all-or-nothing citation integrity at persistence.

Exercises both the pure policy helper AND the real
``SupportAgentService.handle_customer_message_with_handoff()`` persistence path
with deterministic fake graph outputs.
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
from app.modules.agent.models import Conversation
from app.modules.agent.service import (
    SupportAgentService,
    _validate_final_citations_atomically,
)
from app.modules.auth.models import User
from app.modules.organizations.models import Organization

ORG_A = "org-a"


def _cit(cid: str = "cit-1", org_id: Any = ORG_A) -> dict[str, Any]:
    return {"citation_id": cid, "organization_id": org_id, "document_id": "d1"}


def test_atomic_policy_preserves_all_valid_citations() -> None:
    ok, cits, issues = _validate_final_citations_atomically(
        [_cit("cit-1"), _cit("cit-2")],
        ORG_A,
        outcome=AgentOutcome.ANSWERED.value,
    )
    assert ok is True
    assert issues == []
    assert [c["citation_id"] for c in cits] == ["cit-1", "cit-2"]


@pytest.mark.parametrize(
    ("raw_citations", "expected_issue"),
    [
        # Mixed valid + foreign -> ALL rejected atomically!
        (
            [_cit("cit-ok"), _cit("cit-foreign", org_id="org-b")],
            "invalid_final_citation_organization_id",
        ),
        # Mixed valid + missing org -> ALL rejected atomically!
        ([_cit("cit-ok"), {"citation_id": "cit-no-org"}], "invalid_final_citation_organization_id"),
        # Mixed valid + malformed entry -> ALL rejected atomically!
        ([_cit("cit-ok"), "not-a-dict"], "malformed_final_citation_entry"),
        # Duplicate citation ID -> ALL rejected atomically!
        ([_cit("cit-dup"), _cit("cit-dup")], "duplicate_final_citation_id"),
        # Grounded answer with empty or None citations -> rejected atomically!
        ([], "missing_final_citations"),
        (None, "missing_final_citations"),
    ],
)
def test_atomic_policy_rejects_partial_or_invalid_grounded_citations(
    raw_citations: Any, expected_issue: str
) -> None:
    ok, cits, issues = _validate_final_citations_atomically(
        raw_citations,
        ORG_A,
        outcome=AgentOutcome.ANSWERED.value,
    )
    assert ok is False
    assert cits == []
    assert expected_issue in issues


@pytest.mark.parametrize(
    "outcome",
    [
        AgentOutcome.CLARIFICATION.value,
        AgentOutcome.REFUSED.value,
        AgentOutcome.ABSTAINED.value,
        AgentOutcome.HANDOFF_RECOMMENDED.value,
    ],
)
def test_legitimate_no_citation_outcomes_remain_valid(outcome: str) -> None:
    ok, cits, issues = _validate_final_citations_atomically([], ORG_A, outcome=outcome)
    assert ok is True
    assert cits == []
    assert issues == []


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
            subject="Refund help",
            language="en",
            status="open",
        )
        session.add_all([org, user, conv])
        session.commit()
        session.refresh(org)
        session.refresh(user)
        session.refresh(conv)
    return engine, factory, org, conv, user


def test_service_atomically_abstains_and_syncs_message_and_execution_on_mixed_citations() -> None:
    engine, factory, org, conv, user = _make_service_ctx()
    try:

        class _MixedGraph:
            def invoke(self, _state: dict[str, Any], **_kw: Any) -> dict[str, Any]:
                return {
                    "outcome": AgentOutcome.ANSWERED.value,
                    "language": "en",
                    "intent": "refund",
                    "intent_confidence": 0.9,
                    "risk_decision": "normal",
                    "evidence_outcome": EvidenceOutcome.SUFFICIENT.value,
                    "prompt_injection_detected": False,
                    "handoff_recommended": False,
                    "final_response": "Refunds are allowed within 30 days. Secret org-b data.",
                    "final_citations": [
                        _cit("cit-ok", ORG_A),
                        _cit("cit-foreign", "org-b"),
                    ],
                    "verification_issues": [],
                    "step_count": 5,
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
                return_value=_MixedGraph(),
            ),
        ):
            _cust, asst, execution, _handoff = svc.handle_customer_message_with_handoff(
                session,
                organization=org,
                conversation=conv,
                actor=user,
                message_text="What is the refund policy?",
            )
            assert asst.citations_json == []
            assert execution.citations_json == []
            assert execution.outcome == AgentOutcome.ABSTAINED.value
            assert execution.handoff_recommended is True
            assert "Secret org-b data" not in asst.content
            assert "invalid_final_citation_organization_id" in (execution.abstention_reason or "")
            assert "invalid_final_citation_organization_id" in (
                execution.diagnostics_json.get("verification_issues") or []
            )
    finally:
        engine.dispose()
