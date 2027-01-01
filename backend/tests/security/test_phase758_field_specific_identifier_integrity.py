"""Phase 7.5.8 security tests: field-specific UUIDv4 & canonical citation ID contracts.

Exercises actual DB persistence via ``SupportAgentService.handle_customer_message_with_handoff()``
verifying strict RFC 4122 UUIDv4 validation and canonical ``cit:<uuid4>:<uuid4>`` citations
across all diagnostic fields.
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
from app.modules.agent.service import SupportAgentService, _safe_citation_id, _safe_uuid_id
from app.modules.audit.models import AuditEvent
from app.modules.auth.models import User
from app.modules.organizations.models import Organization

ORG_A = "org-a"
UUID_VER = "11111111-2222-4333-8444-555555555555"
UUID_CHUNK = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
UUID_DOC = "99999999-8888-4777-8666-555555555555"
CANON_CIT = f"cit:{UUID_VER}:{UUID_CHUNK}"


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
    "bad_uuid",
    [
        UUID_CHUNK.upper(),  # uppercase hex letters
        f" {UUID_VER} ",  # whitespace padding
        "11111111-2222-1333-8444-555555555555",  # UUIDv1 (wrong version)
        "11111111-2222-4333-0444-555555555555",  # non-RFC4122 variant
        "11111111222243338444555555555555",  # missing hyphens
        "short-id",  # short lowercase text
        "secret-doc-name",  # short free text
        "doc_secret_value",  # underscore-separated
        "",
        None,
        123,
    ],
)
def test_safe_uuid_id_rejects_non_canonical_or_non_v4_values(bad_uuid: Any) -> None:
    assert _safe_uuid_id(bad_uuid) is None


@pytest.mark.parametrize(
    "bad_cit",
    [
        f"cit:{UUID_CHUNK.upper()}:{UUID_VER}",
        f"cit:{UUID_VER}:not-a-uuid",
        f"cit:secret:{UUID_CHUNK}",
        f"cit:{UUID_VER}:{UUID_CHUNK}:extra",
        f"ref:{UUID_VER}:{UUID_CHUNK}",
        "cit-refund-30",
        "cit:a:b",
        "cit:foo_bar:baz_qux",
        "cit:" + "x" * 60 + ":" + UUID_CHUNK,
        "",
        None,
    ],
)
def test_safe_citation_id_rejects_non_canonical_citations(bad_cit: Any) -> None:
    assert _safe_citation_id(bad_cit) is None


def test_service_enforces_field_specific_contracts_and_preserves_valid_values() -> None:
    msg, ex, audit = _run_state(
        {
            "outcome": AgentOutcome.ABSTAINED.value,
            "language": "en",
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": "I do not have enough verified information.",
            "final_citations": [],
            "quarantined_chunks": [
                {
                    "chunk_id": UUID_CHUNK,
                    "document_id": UUID_DOC,
                    "citation_id": CANON_CIT,
                    "reason": "indirect_prompt_injection",
                    "pattern_count": 2,
                },
                {
                    # Put UUID in citation_id and short text in chunk_id/document_id -> all dropped!
                    "chunk_id": "short-text",
                    "document_id": "doc-text",
                    "citation_id": UUID_VER,
                    "reason": "quarantined",
                },
            ],
            "claim_verification_results": [
                {
                    "supported": True,
                    "citation_ids": [CANON_CIT, "cit-short", UUID_CHUNK, "cit:foo:bar"],
                    "issues": ["uncovered_factual_unit:secret_text"],
                }
            ],
            "conflicts": [
                {
                    "attribute": "refund_days",
                    "chunk_ids": [UUID_CHUNK, "short-chunk", CANON_CIT],
                    "values": ["14", "30"],
                }
            ],
        }
    )
    assert msg.content == "I do not have enough verified information."
    assert len(ex.diagnostics_json["quarantined_chunks"]) == 2
    q = ex.diagnostics_json["quarantined_chunks"][0]
    assert q["chunk_id"] == UUID_CHUNK
    assert q["document_id"] == UUID_DOC
    assert q["citation_id"] == CANON_CIT
    q_dropped = ex.diagnostics_json["quarantined_chunks"][1]
    assert q_dropped == {"reason": "quarantined"}

    cr = ex.diagnostics_json["claim_verification_results"][0]
    assert cr["citation_ids"] == [CANON_CIT]
    assert cr["issues"] == ["uncovered_factual_unit:redacted"]

    cf = ex.diagnostics_json["conflicts"][0]
    assert cf["attribute"] == "refund_days"
    assert cf["chunk_ids"] == [UUID_CHUNK]
    assert cf["value_count"] == 2
    assert "short-text" not in json.dumps(ex.diagnostics_json)
    assert "cit:foo:bar" not in json.dumps(ex.diagnostics_json)
    assert "short-chunk" not in json.dumps(audit.metadata_json)
