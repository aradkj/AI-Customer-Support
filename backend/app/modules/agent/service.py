"""SupportAgentService orchestrating authz, bounded memory, LangGraph, persistence & audit."""

import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import request_id_ctx
from app.core.tenant import apply_db_tenant_context
from app.core.types import AgentOutcome, AuditOutcome, ConversationStatus, MessageRole
from app.modules.agent.graph import build_support_agent_graph
from app.modules.agent.models import AgentExecution, Conversation, ConversationMessage
from app.modules.agent.safety import APPROVED_HISTORY_ROLES
from app.modules.agent.state import AgentState
from app.modules.audit.service import AuditService
from app.modules.auth.models import User
from app.modules.knowledge.retrieval import HybridRetrievalService
from app.modules.organizations.models import Organization
from app.modules.providers.router_service import ModelRouterService, get_or_default_ai_config
from app.modules.tickets.service import TicketService, map_agent_outcome_to_handoff_reason


def _sanitize_final_citations_for_persistence(
    raw_citations: object,
    trusted_org_id: str,
) -> list[dict[str, object]]:
    """Fail-closed persistence boundary filter for agent final_citations (Phase 7.5)."""
    if not isinstance(raw_citations, (list, tuple)):
        return []
    safe: list[dict[str, object]] = []
    seen_cids: set[str] = set()
    for entry in raw_citations:
        if not isinstance(entry, dict):
            continue
        cid = entry.get("citation_id")
        org_id = entry.get("organization_id")
        if not isinstance(cid, str) or not cid.strip():
            continue
        if not isinstance(org_id, str) or not org_id.strip() or org_id != trusted_org_id:
            continue
        cid_clean = cid.strip()
        if cid_clean in seen_cids:
            continue
        seen_cids.add(cid_clean)
        safe.append(dict(entry))
    return safe


class SupportAgentService:
    """Executes the single-agent LangGraph workflow with strict tenant isolation."""

    def __init__(
        self,
        *,
        settings: Settings,
        retrieval_service: HybridRetrievalService,
        router_service: ModelRouterService,
        audit_service: AuditService | None = None,
    ) -> None:
        self._settings = settings
        self._retrieval = retrieval_service
        self._router = router_service
        self._audit = audit_service or AuditService()

    def load_bounded_history(
        self,
        session: Session,
        *,
        organization_id: str,
        conversation_id: str,
    ) -> list[dict[str, str]]:
        """Load recent customer-visible messages only (excludes internal notes & system roles)."""
        rows = (
            session.execute(
                select(ConversationMessage)
                .where(
                    ConversationMessage.organization_id == organization_id,
                    ConversationMessage.conversation_id == conversation_id,
                    ConversationMessage.is_internal.is_(False),
                    ConversationMessage.role.in_(tuple(APPROVED_HISTORY_ROLES)),
                )
                .order_by(ConversationMessage.created_at.desc())
                .limit(self._settings.agent_max_history_messages)
            )
            .scalars()
            .all()
        )
        ordered = list(reversed(rows))
        bounded: list[dict[str, str]] = []
        total_chars = 0
        for msg in ordered:
            if total_chars + len(msg.content) > self._settings.agent_max_history_chars:
                break
            bounded.append({"role": msg.role, "content": msg.content})
            total_chars += len(msg.content)
        return bounded

    def handle_customer_message(
        self,
        session: Session,
        *,
        organization: Organization,
        conversation: Conversation,
        actor: User,
        message_text: str,
    ) -> tuple[ConversationMessage, ConversationMessage, AgentExecution]:
        cust, asst, execution, _handoff = self.handle_customer_message_with_handoff(
            session,
            organization=organization,
            conversation=conversation,
            actor=actor,
            message_text=message_text,
        )
        return cust, asst, execution

    def handle_customer_message_with_handoff(
        self,
        session: Session,
        *,
        organization: Organization,
        conversation: Conversation,
        actor: User,
        message_text: str,
    ) -> tuple[ConversationMessage, ConversationMessage, AgentExecution, dict[str, object]]:
        if conversation.organization_id != organization.id:
            raise NotFoundError("Conversation not found.", code="conversation_not_found")
        if conversation.status == ConversationStatus.CLOSED.value:
            raise ConflictError(
                "Cannot submit a new message to a closed conversation.",
                code="conversation_closed",
            )

        org_id = organization.id
        conv_id = conversation.id
        collection_id = conversation.collection_id
        actor_id = actor.id
        actor_email = actor.email
        req_id = request_id_ctx.get()

        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
        history = self.load_bounded_history(
            session, organization_id=org_id, conversation_id=conv_id
        )

        # Persist customer message first.
        customer_msg = ConversationMessage(
            organization_id=org_id,
            conversation_id=conv_id,
            role=MessageRole.CUSTOMER.value,
            content=message_text.strip(),
            is_internal=False,
        )
        session.add(customer_msg)
        session.flush()
        customer_msg_id = customer_msg.id
        session.commit()

        # Run LangGraph workflow inside strict org-scoped RLS context.
        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
        ai_cfg = get_or_default_ai_config(
            session,
            organization_id=org_id,
            default_local_model=self._settings.default_local_model,
            default_embedding_model=self._settings.embedding_model,
            default_embedding_dimensions=self._settings.embedding_dimensions,
        )
        # Re-load detached-safe org object for router after commit
        org_row = session.get(Organization, org_id)
        if org_row is None:
            raise NotFoundError("Organization not found.", code="organization_not_found")

        compiled = build_support_agent_graph(
            session=session,
            organization=org_row,
            ai_config=ai_cfg,
            retrieval_service=self._retrieval,
            router_service=self._router,
            max_excerpt_chars=self._settings.agent_max_excerpt_chars,
            min_score_threshold=self._settings.rag_min_score_threshold,
        )

        t0 = time.perf_counter()
        initial_state: AgentState = {
            "organization_id": org_id,
            "conversation_id": conv_id,
            "customer_message_id": customer_msg_id,
            "collection_id": collection_id,
            "request_id": req_id,
            "customer_message": message_text.strip(),
            "history": history,
            "step_timings_ms": {},
            "step_count": 0,
        }
        final_state: AgentState = compiled.invoke(
            initial_state,
            config={"recursion_limit": self._settings.agent_max_graph_steps},
        )
        total_latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        # Re-apply RLS context in case router_service committed usage event.
        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)

        safe_citations = _sanitize_final_citations_for_persistence(
            final_state.get("final_citations"), org_id
        )
        assistant_msg = ConversationMessage(
            organization_id=org_id,
            conversation_id=conv_id,
            role=MessageRole.ASSISTANT.value,
            content=str(final_state.get("final_response") or ""),
            is_internal=False,
            language=str(final_state.get("language") or "en"),
            citations_json=safe_citations,
        )
        session.add(assistant_msg)
        session.flush()

        execution = AgentExecution(
            organization_id=org_id,
            conversation_id=conv_id,
            customer_message_id=customer_msg_id,
            assistant_message_id=assistant_msg.id,
            request_id=req_id,
            outcome=str(final_state.get("outcome") or "failed"),
            language=str(final_state.get("language") or "en"),
            intent=str(final_state.get("intent") or "unknown"),
            intent_confidence=float(final_state.get("intent_confidence") or 0.0),
            risk_decision=str(final_state.get("risk_decision") or "normal"),
            data_classification=final_state.get("data_classification"),
            evidence_outcome=str(final_state.get("evidence_outcome") or "insufficient"),
            prompt_injection_detected=bool(final_state.get("prompt_injection_detected")),
            handoff_recommended=bool(final_state.get("handoff_recommended")),
            handoff_reason=final_state.get("handoff_reason"),
            abstention_reason=final_state.get("abstention_reason"),
            provider_id=final_state.get("provider_id"),
            model_id=final_state.get("model_id"),
            citations_json=safe_citations,
            diagnostics_json={
                "risk_reasons": final_state.get("risk_reasons") or [],
                "evidence_reasons": final_state.get("evidence_reasons") or [],
                "retrieved_evidence_count": int(final_state.get("retrieved_evidence_count") or 0),
                "indirect_injection_detected": bool(final_state.get("indirect_injection_detected")),
                "quarantined_chunks": final_state.get("quarantined_chunks") or [],
                "claim_verification_results": final_state.get("claim_verification_results") or [],
                "verification_issues": final_state.get("verification_issues") or [],
                "conflicts": final_state.get("conflicts") or [],
                "step_timings_ms": final_state.get("step_timings_ms") or {},
            },
            total_latency_ms=total_latency_ms,
            step_count=int(final_state.get("step_count") or 0),
        )
        session.add(execution)

        conv_row = session.get(Conversation, conv_id)
        if conv_row is not None:
            conv_row.language = str(final_state.get("language") or conv_row.language)
            if final_state.get("handoff_recommended"):
                conv_row.handoff_recommended = True
                conv_row.handoff_reason = final_state.get("handoff_reason")
                conv_row.status = ConversationStatus.HANDOFF_REQUESTED.value

        self._audit.record(
            session,
            action="agent.execution_completed",
            target_type="agent_execution",
            target_id=execution.id,
            organization_id=org_id,
            actor_user_id=actor_id,
            actor_email=actor_email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "conversation_id": conv_id,
                "outcome": execution.outcome,
                "intent": execution.intent,
                "risk_decision": execution.risk_decision,
                "evidence_outcome": execution.evidence_outcome,
                "prompt_injection_detected": execution.prompt_injection_detected,
                "indirect_injection_detected": bool(final_state.get("indirect_injection_detected")),
                "quarantined_chunk_count": len(final_state.get("quarantined_chunks") or []),
                "handoff_recommended": execution.handoff_recommended,
            },
        )
        session.flush()
        execution_id = execution.id
        conv_subject = conv_row.subject if conv_row is not None else ""
        conv_owner_id = conv_row.owner_user_id if conv_row is not None else actor_id
        exec_outcome = execution.outcome
        exec_ev_outcome = execution.evidence_outcome
        exec_handoff = execution.handoff_recommended
        exec_handoff_reason = execution.handoff_reason
        exec_inj = execution.prompt_injection_detected
        exec_citations = list(execution.citations_json or [])
        exec_diag = dict(execution.diagnostics_json or {})
        session.commit()

        handoff_info: dict[str, object] = {
            "handoff_ticket_id": None,
            "handoff_ticket_number": None,
            "handoff_ticket_created": False,
            "ticket_creation_status": None,
        }
        needs_handoff = exec_handoff or exec_outcome in {
            AgentOutcome.HANDOFF_RECOMMENDED.value,
            AgentOutcome.ABSTAINED.value,
        }
        if needs_handoff:
            reason_enum = map_agent_outcome_to_handoff_reason(
                outcome=exec_outcome,
                evidence_outcome=exec_ev_outcome,
                risk_reasons=list(exec_diag.get("risk_reasons") or []),  # type: ignore[arg-type]
                prompt_injection_detected=exec_inj,
                verification_issues=list(exec_diag.get("verification_issues") or []),  # type: ignore[arg-type]
                handoff_reason_text=exec_handoff_reason,
            )
            summary = (
                f"AI outcome: {exec_outcome}; evidence: {exec_ev_outcome}; "
                f"reason: {reason_enum.value}."
            )
            try:
                ticket, created = TicketService(
                    audit_service=self._audit
                ).create_or_get_handoff_ticket(
                    session,
                    organization_id=org_id,
                    conversation_id=conv_id,
                    customer_user_id=conv_owner_id,
                    actor=actor,
                    agent_execution_id=execution_id,
                    subject=conv_subject or "AI Support Handoff",
                    description=message_text.strip(),
                    handoff_reason=reason_enum,
                    handoff_summary=summary,
                    evidence_refs=exec_citations,
                )
                handoff_info = {
                    "handoff_ticket_id": ticket.id,
                    "handoff_ticket_number": ticket.ticket_number,
                    "handoff_ticket_created": created,
                    "ticket_creation_status": "created" if created else "reused",
                }
            except Exception:
                session.rollback()
                apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
                handoff_info = {
                    "handoff_ticket_id": None,
                    "handoff_ticket_number": None,
                    "handoff_ticket_created": False,
                    "ticket_creation_status": "failed",
                }

        return customer_msg, assistant_msg, execution, handoff_info
