"""TicketService: lifecycle state machine, optimistic concurrency, idempotent AI handoff & audit."""

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.tenant import apply_db_tenant_context
from app.core.types import (
    AuditOutcome,
    HandoffReason,
    MembershipStatus,
    MessageRole,
    OrgRole,
    TicketMessageType,
    TicketPriority,
    TicketSource,
    TicketStatus,
)
from app.modules.agent.models import ConversationMessage
from app.modules.audit.service import AuditService
from app.modules.auth.models import User
from app.modules.events.bus import org_event_bus
from app.modules.integrations.outbox import enqueue_org_event
from app.modules.organizations.models import OrganizationMembership
from app.modules.organizations.permissions import Permission, has_permission
from app.modules.tickets.models import (
    Ticket,
    TicketAssignmentHistory,
    TicketEscalation,
    TicketMessage,
)

# Roles eligible to be assigned as support operators.
OPERATOR_ROLES = frozenset(
    {
        OrgRole.SUPPORT_AGENT.value,
        OrgRole.SUPERVISOR.value,
        OrgRole.ORG_ADMIN.value,
        OrgRole.OWNER.value,
    }
)

ACTIVE_TICKET_STATUSES = frozenset(
    {
        TicketStatus.OPEN.value,
        TicketStatus.ASSIGNED.value,
        TicketStatus.IN_PROGRESS.value,
        TicketStatus.WAITING_FOR_CUSTOMER.value,
        TicketStatus.WAITING_FOR_INTERNAL_REVIEW.value,
    }
)

# Explicit lifecycle transition matrix (enforced strictly in service layer).
ALLOWED_TICKET_TRANSITIONS: dict[TicketStatus, frozenset[TicketStatus]] = {
    TicketStatus.OPEN: frozenset(
        {
            TicketStatus.ASSIGNED,
            TicketStatus.IN_PROGRESS,
            TicketStatus.WAITING_FOR_CUSTOMER,
            TicketStatus.WAITING_FOR_INTERNAL_REVIEW,
            TicketStatus.RESOLVED,
            TicketStatus.CLOSED,
        }
    ),
    TicketStatus.ASSIGNED: frozenset(
        {
            TicketStatus.OPEN,
            TicketStatus.IN_PROGRESS,
            TicketStatus.WAITING_FOR_CUSTOMER,
            TicketStatus.WAITING_FOR_INTERNAL_REVIEW,
            TicketStatus.RESOLVED,
            TicketStatus.CLOSED,
        }
    ),
    TicketStatus.IN_PROGRESS: frozenset(
        {
            TicketStatus.ASSIGNED,
            TicketStatus.WAITING_FOR_CUSTOMER,
            TicketStatus.WAITING_FOR_INTERNAL_REVIEW,
            TicketStatus.RESOLVED,
            TicketStatus.CLOSED,
        }
    ),
    TicketStatus.WAITING_FOR_CUSTOMER: frozenset(
        {
            TicketStatus.IN_PROGRESS,
            TicketStatus.WAITING_FOR_INTERNAL_REVIEW,
            TicketStatus.RESOLVED,
            TicketStatus.CLOSED,
        }
    ),
    TicketStatus.WAITING_FOR_INTERNAL_REVIEW: frozenset(
        {
            TicketStatus.ASSIGNED,
            TicketStatus.IN_PROGRESS,
            TicketStatus.WAITING_FOR_CUSTOMER,
            TicketStatus.RESOLVED,
            TicketStatus.CLOSED,
        }
    ),
    TicketStatus.RESOLVED: frozenset(
        {
            TicketStatus.OPEN,
            TicketStatus.IN_PROGRESS,
            TicketStatus.CLOSED,
        }
    ),
    TicketStatus.CLOSED: frozenset(
        {
            TicketStatus.OPEN,  # Explicit authorized reopen only
        }
    ),
}

_CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def normalize_category(raw: str) -> str:
    cleaned = raw.strip().lower().replace(" ", "_")
    if not _CATEGORY_RE.match(cleaned):
        raise ValidationAppError(
            "Category must be lowercase alphanumeric with '-' or '_' (max 64 chars).",
            code="invalid_ticket_category",
        )
    return cleaned


def is_valid_transition(current: TicketStatus, target: TicketStatus) -> bool:
    return target in ALLOWED_TICKET_TRANSITIONS.get(current, frozenset())


def map_agent_outcome_to_handoff_reason(
    *,
    outcome: str,
    evidence_outcome: str,
    risk_reasons: list[str],
    prompt_injection_detected: bool,
    verification_issues: list[str],
    handoff_reason_text: str | None = None,
) -> HandoffReason:
    """Map Phase 4 agent execution diagnostics into a typed HandoffReason enum."""
    reason_lower = (handoff_reason_text or "").lower()
    if "explicit_human_agent_request" in risk_reasons:
        return HandoffReason.CUSTOMER_REQUESTED_HUMAN
    if prompt_injection_detected or "indirect_prompt_injection" in reason_lower:
        return HandoffReason.PROMPT_INJECTION_CONCERN
    if "high_risk_legal_or_security_keyword" in risk_reasons:
        return HandoffReason.HIGH_RISK_REQUEST
    if evidence_outcome == "contradictory":
        return HandoffReason.CONTRADICTORY_EVIDENCE
    if evidence_outcome == "outdated":
        return HandoffReason.OUTDATED_EVIDENCE
    if verification_issues or "response_verification" in reason_lower:
        if any("unavailable" in i or "timeout" in i for i in verification_issues):
            return HandoffReason.PROVIDER_FAILURE
        return HandoffReason.RESPONSE_VERIFICATION_FAILURE
    if evidence_outcome == "verification_failed":
        return HandoffReason.PROVIDER_FAILURE
    if evidence_outcome == "insufficient":
        return HandoffReason.INSUFFICIENT_EVIDENCE
    if outcome == "refused":
        return HandoffReason.UNSAFE_REQUEST
    return HandoffReason.OTHER


def _default_priority_for_handoff(reason: HandoffReason) -> TicketPriority:
    if reason in {
        HandoffReason.PROMPT_INJECTION_CONCERN,
        HandoffReason.HIGH_RISK_REQUEST,
    }:
        return TicketPriority.HIGH
    if reason == HandoffReason.CUSTOMER_REQUESTED_HUMAN:
        return TicketPriority.NORMAL
    return TicketPriority.NORMAL


class TicketService:
    """Tenant-scoped ticketing, assignment, escalation, idempotent handoff & audit service."""

    def __init__(self, *, audit_service: AuditService | None = None) -> None:
        self._audit = audit_service or AuditService()

    def _allocate_ticket_number(self, session: Session, organization_id: str) -> str:
        """Atomically allocate the next sequential per-organization ticket number.

        Uses a single ``INSERT ... ON CONFLICT DO UPDATE ... RETURNING`` statement
        compatible with both PostgreSQL (row-locked under READ COMMITTED) and SQLite 3.35+.
        Rolls back transactionally if ticket insertion fails.
        """
        now = _utc_now()
        allocated = session.execute(
            text(
                """
                INSERT INTO ticket_counters (organization_id, next_number, updated_at)
                VALUES (:org_id, 2, :now)
                ON CONFLICT (organization_id) DO UPDATE
                SET next_number = ticket_counters.next_number + 1,
                    updated_at = EXCLUDED.updated_at
                RETURNING next_number - 1
                """
            ),
            {"org_id": organization_id, "now": now},
        ).scalar_one()
        return f"SUP-{int(allocated):06d}"

    def _require_actor_permission(
        self,
        session: Session,
        *,
        organization_id: str,
        actor: User,
        permission: Permission,
    ) -> OrganizationMembership:
        """Enforce RBAC at the service/domain boundary (fail closed if membership missing)."""
        membership = session.execute(
            select(OrganizationMembership).where(
                OrganizationMembership.organization_id == organization_id,
                OrganizationMembership.user_id == actor.id,
                OrganizationMembership.status == MembershipStatus.ACTIVE.value,
            )
        ).scalar_one_or_none()
        if membership is None or not has_permission(OrgRole(membership.role), permission):
            raise ForbiddenError(
                f"Missing required permission: {permission.value}.",
                code="permission_denied",
            )
        return membership

    def _assert_not_closed(self, ticket: Ticket) -> None:
        if ticket.status == TicketStatus.CLOSED.value:
            raise ConflictError(
                "Closed tickets cannot be modified; reopen explicitly first.",
                code="ticket_closed",
            )

    def _atomic_bump_version(
        self,
        session: Session,
        *,
        ticket: Ticket,
        expected_version: int | None,
        values: dict[str, Any],
    ) -> Ticket:
        """Apply optimistic concurrency update atomically at the database level."""
        ver_to_match = expected_version if expected_version is not None else ticket.version
        if expected_version is not None and ticket.version != expected_version:
            raise ConflictError(
                "Ticket was modified by another operation. Refresh and retry.",
                code="ticket_version_conflict",
            )
        update_values = {
            **values,
            "version": ver_to_match + 1,
            "updated_at": _utc_now(),
        }
        result = session.execute(
            update(Ticket)
            .where(
                Ticket.id == ticket.id,
                Ticket.organization_id == ticket.organization_id,
                Ticket.version == ver_to_match,
            )
            .values(**update_values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            raise ConflictError(
                "Ticket was modified concurrently. Refresh and retry.",
                code="ticket_version_conflict",
            )
        session.expire(ticket)
        refreshed = session.get(Ticket, ticket.id)
        if refreshed is None:
            raise NotFoundError("Ticket not found.", code="ticket_not_found")
        return refreshed

    def _validate_operator_assignee(
        self,
        session: Session,
        *,
        organization_id: str,
        assignee_user_id: str,
    ) -> OrganizationMembership:
        membership = session.execute(
            select(OrganizationMembership).where(
                OrganizationMembership.organization_id == organization_id,
                OrganizationMembership.user_id == assignee_user_id,
                OrganizationMembership.status == MembershipStatus.ACTIVE.value,
            )
        ).scalar_one_or_none()
        if membership is None or membership.role not in OPERATOR_ROLES:
            raise ValidationAppError(
                "Assignee must be an active support operator in this organization.",
                code="invalid_ticket_assignee",
            )
        return membership

    def get_ticket(
        self,
        session: Session,
        *,
        organization_id: str,
        ticket_id: str,
    ) -> Ticket:
        ticket = session.execute(
            select(Ticket).where(
                Ticket.id == ticket_id,
                Ticket.organization_id == organization_id,
            )
        ).scalar_one_or_none()
        if ticket is None:
            raise NotFoundError("Ticket not found.", code="ticket_not_found")
        return ticket

    def create_ticket(
        self,
        session: Session,
        *,
        organization_id: str,
        actor: User,
        subject: str,
        description: str,
        priority: TicketPriority = TicketPriority.NORMAL,
        category: str = "general",
        source: TicketSource = TicketSource.CUSTOMER,
        customer_user_id: str | None = None,
        conversation_id: str | None = None,
    ) -> Ticket:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        norm_cat = normalize_category(category)
        cust_id = customer_user_id or actor.id

        if conversation_id is not None:
            existing_active = session.execute(
                select(Ticket).where(
                    Ticket.organization_id == organization_id,
                    Ticket.active_conversation_lock == conversation_id,
                )
            ).scalar_one_or_none()
            if existing_active is not None:
                raise ConflictError(
                    "An active ticket already exists for this conversation.",
                    code="active_conversation_ticket_conflict",
                )

        ticket = Ticket(
            organization_id=organization_id,
            ticket_number=self._allocate_ticket_number(session, organization_id),
            customer_user_id=cust_id,
            conversation_id=conversation_id,
            active_conversation_lock=conversation_id if conversation_id else None,
            subject=subject.strip(),
            description=description.strip(),
            status=TicketStatus.OPEN.value,
            priority=priority.value,
            category=norm_cat,
            source=source.value,
            created_by_user_id=actor.id,
            last_modified_by_user_id=actor.id,
        )
        session.add(ticket)
        try:
            session.flush()
        except IntegrityError as exc:
            session.rollback()
            raise ConflictError(
                "An active ticket already exists for this conversation.",
                code="active_conversation_ticket_conflict",
            ) from exc

        session.add(
            TicketMessage(
                organization_id=organization_id,
                ticket_id=ticket.id,
                author_user_id=actor.id,
                message_type=TicketMessageType.CUSTOMER_REPLY.value,
                content=description.strip(),
                is_internal=False,
            )
        )
        self._audit.record(
            session,
            action="ticket.created",
            target_type="ticket",
            target_id=ticket.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "ticket_number": ticket.ticket_number,
                "source": ticket.source,
                "priority": ticket.priority,
                "category": ticket.category,
                "conversation_id": conversation_id,
            },
        )
        event_payload = {
            "ticket_id": ticket.id,
            "ticket_number": ticket.ticket_number,
            "status": ticket.status,
            "priority": ticket.priority,
            "category": ticket.category,
            "source": ticket.source,
        }
        enqueue_org_event(
            session,
            organization_id=organization_id,
            event_type="ticket.created",
            payload=event_payload,
            idempotency_key=f"ticket.created:{ticket.id}:v{ticket.version}",
        )
        session.flush()
        session.commit()
        org_event_bus.publish(
            organization_id=organization_id,
            event_type="ticket.created",
            payload={
                "ticket_id": ticket.id,
                "ticket_number": ticket.ticket_number,
                "status": ticket.status,
                "priority": ticket.priority,
            },
            is_internal_only=False,
        )
        return ticket

    def create_or_get_handoff_ticket(
        self,
        session: Session,
        *,
        organization_id: str,
        conversation_id: str,
        customer_user_id: str | None,
        actor: User,
        agent_execution_id: str,
        subject: str,
        description: str,
        handoff_reason: HandoffReason,
        handoff_summary: str,
        evidence_refs: list[dict[str, Any]] | None = None,
        priority: TicketPriority | None = None,
        category: str = "support",
    ) -> tuple[Ticket, bool]:
        """Idempotently create or reuse the active handoff ticket for a conversation.

        Returns ``(ticket, created)``. Uses unique constraints on
        ``(organization_id, agent_execution_id)`` and
        ``(organization_id, active_conversation_lock)`` so retries and concurrent requests
        never create uncontrolled duplicate tickets.
        """
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)

        # 1. Exact execution retry check
        existing_exec = session.execute(
            select(Ticket).where(
                Ticket.organization_id == organization_id,
                Ticket.agent_execution_id == agent_execution_id,
            )
        ).scalar_one_or_none()
        if existing_exec is not None:
            return existing_exec, False

        # 2. Existing active ticket for the conversation
        existing_active = session.execute(
            select(Ticket).where(
                Ticket.organization_id == organization_id,
                Ticket.active_conversation_lock == conversation_id,
            )
        ).scalar_one_or_none()
        if existing_active is not None:
            # Append a concise system event linking the new handoff occurrence.
            session.add(
                TicketMessage(
                    organization_id=organization_id,
                    ticket_id=existing_active.id,
                    author_user_id=None,
                    message_type=TicketMessageType.SYSTEM_EVENT.value,
                    content=f"Additional AI handoff event recorded ({handoff_reason.value}).",
                    is_internal=True,
                )
            )
            self._audit.record(
                session,
                action="ticket.handoff_deduplicated",
                target_type="ticket",
                target_id=existing_active.id,
                organization_id=organization_id,
                actor_user_id=actor.id,
                actor_email=actor.email,
                outcome=AuditOutcome.SUCCESS,
                metadata={
                    "conversation_id": conversation_id,
                    "agent_execution_id": agent_execution_id,
                    "handoff_reason": handoff_reason.value,
                },
            )
            session.flush()
            session.commit()
            return existing_active, False

        norm_cat = normalize_category(category)
        prio = priority or _default_priority_for_handoff(handoff_reason)

        try:
            ticket = Ticket(
                organization_id=organization_id,
                ticket_number=self._allocate_ticket_number(session, organization_id),
                customer_user_id=customer_user_id,
                conversation_id=conversation_id,
                active_conversation_lock=conversation_id,
                agent_execution_id=agent_execution_id,
                subject=(subject or "Support Handoff Request").strip()[:200],
                description=description.strip(),
                status=TicketStatus.OPEN.value,
                priority=prio.value,
                category=norm_cat,
                source=TicketSource.AI_HANDOFF.value,
                handoff_reason=handoff_reason.value,
                handoff_summary=handoff_summary.strip()[:1000],
                evidence_refs_json=list(evidence_refs or []),
                created_by_user_id=actor.id,
                last_modified_by_user_id=actor.id,
            )
            session.add(ticket)
            session.flush()

            session.add(
                TicketMessage(
                    organization_id=organization_id,
                    ticket_id=ticket.id,
                    author_user_id=None,
                    message_type=TicketMessageType.SYSTEM_EVENT.value,
                    content=(
                        f"Ticket created from AI handoff (reason: {handoff_reason.value}). "
                        "No human operator has been notified yet."
                    ),
                    is_internal=False,
                )
            )
            self._audit.record(
                session,
                action="ticket.handoff_created",
                target_type="ticket",
                target_id=ticket.id,
                organization_id=organization_id,
                actor_user_id=actor.id,
                actor_email=actor.email,
                outcome=AuditOutcome.SUCCESS,
                metadata={
                    "ticket_number": ticket.ticket_number,
                    "conversation_id": conversation_id,
                    "agent_execution_id": agent_execution_id,
                    "handoff_reason": handoff_reason.value,
                    "priority": prio.value,
                },
            )
            enqueue_org_event(
                session,
                organization_id=organization_id,
                event_type="ticket.created",
                payload={
                    "ticket_id": ticket.id,
                    "ticket_number": ticket.ticket_number,
                    "status": ticket.status,
                    "priority": ticket.priority,
                    "category": ticket.category,
                    "source": ticket.source,
                },
                idempotency_key=f"ticket.created:{ticket.id}:v{ticket.version}",
            )
            session.flush()
            session.commit()
            return ticket, True
        except IntegrityError:
            session.rollback()
            apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
            winner = session.execute(
                select(Ticket).where(
                    Ticket.organization_id == organization_id,
                    or_(
                        Ticket.agent_execution_id == agent_execution_id,
                        Ticket.active_conversation_lock == conversation_id,
                    ),
                )
            ).scalar_one_or_none()
            if winner is not None:
                return winner, False
            raise

    def assign_ticket(
        self,
        session: Session,
        *,
        organization_id: str,
        ticket_id: str,
        actor: User,
        assignee_user_id: str,
        reason: str = "",
        expected_version: int | None = None,
    ) -> Ticket:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        ticket = self.get_ticket(session, organization_id=organization_id, ticket_id=ticket_id)
        self._assert_not_closed(ticket)
        self._validate_operator_assignee(
            session, organization_id=organization_id, assignee_user_id=assignee_user_id
        )

        prev_assignee = ticket.assigned_to_user_id
        action = "ticket.reassigned" if prev_assignee else "ticket.assigned"
        values: dict[str, Any] = {
            "assigned_to_user_id": assignee_user_id,
            "last_modified_by_user_id": actor.id,
        }
        if ticket.first_assigned_at is None:
            values["first_assigned_at"] = _utc_now()
        if ticket.status == TicketStatus.OPEN.value:
            values["status"] = TicketStatus.ASSIGNED.value

        try:
            updated = self._atomic_bump_version(
                session, ticket=ticket, expected_version=expected_version, values=values
            )
        except IntegrityError as exc:
            session.rollback()
            raise ConflictError(
                "Another active ticket already exists for this conversation.",
                code="active_conversation_ticket_conflict",
            ) from exc
        session.add(
            TicketAssignmentHistory(
                organization_id=organization_id,
                ticket_id=updated.id,
                previous_assignee_id=prev_assignee,
                new_assignee_id=assignee_user_id,
                assigned_by_user_id=actor.id,
                reason=reason.strip(),
            )
        )
        self._audit.record(
            session,
            action=action,
            target_type="ticket",
            target_id=updated.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "previous_assignee_id": prev_assignee,
                "new_assignee_id": assignee_user_id,
            },
        )
        enqueue_org_event(
            session,
            organization_id=organization_id,
            event_type="ticket.assigned",
            payload={
                "ticket_id": updated.id,
                "ticket_number": updated.ticket_number,
                "status": updated.status,
                "assigned_to_user_id": assignee_user_id,
            },
            idempotency_key=f"ticket.assigned:{updated.id}:v{updated.version}",
        )
        session.flush()
        session.commit()
        return updated

    def unassign_ticket(
        self,
        session: Session,
        *,
        organization_id: str,
        ticket_id: str,
        actor: User,
        reason: str = "",
        expected_version: int | None = None,
    ) -> Ticket:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        ticket = self.get_ticket(session, organization_id=organization_id, ticket_id=ticket_id)
        self._assert_not_closed(ticket)

        prev_assignee = ticket.assigned_to_user_id
        values: dict[str, Any] = {
            "assigned_to_user_id": None,
            "last_modified_by_user_id": actor.id,
        }
        if ticket.status == TicketStatus.ASSIGNED.value:
            values["status"] = TicketStatus.OPEN.value

        try:
            updated = self._atomic_bump_version(
                session, ticket=ticket, expected_version=expected_version, values=values
            )
        except IntegrityError as exc:
            session.rollback()
            raise ConflictError(
                "Another active ticket already exists for this conversation.",
                code="active_conversation_ticket_conflict",
            ) from exc
        session.add(
            TicketAssignmentHistory(
                organization_id=organization_id,
                ticket_id=updated.id,
                previous_assignee_id=prev_assignee,
                new_assignee_id=None,
                assigned_by_user_id=actor.id,
                reason=reason.strip(),
            )
        )
        self._audit.record(
            session,
            action="ticket.unassigned",
            target_type="ticket",
            target_id=updated.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"previous_assignee_id": prev_assignee},
        )
        session.flush()
        session.commit()
        return updated

    def transition_status(
        self,
        session: Session,
        *,
        organization_id: str,
        ticket_id: str,
        actor: User,
        target_status: TicketStatus,
        reason: str = "",
        expected_version: int | None = None,
    ) -> Ticket:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        ticket = self.get_ticket(session, organization_id=organization_id, ticket_id=ticket_id)
        current = TicketStatus(ticket.status)
        if not is_valid_transition(current, target_status):
            raise ConflictError(
                f"Invalid ticket status transition: {current.value} -> {target_status.value}.",
                code="invalid_ticket_transition",
            )

        now = _utc_now()
        values: dict[str, Any] = {
            "status": target_status.value,
            "last_modified_by_user_id": actor.id,
        }
        action = "ticket.status_changed"

        if target_status == TicketStatus.RESOLVED:
            values["resolved_at"] = now
            values["active_conversation_lock"] = None
            action = "ticket.resolved"
        elif target_status == TicketStatus.CLOSED:
            values["closed_at"] = now
            values["active_conversation_lock"] = None
            action = "ticket.closed"
        elif current in {TicketStatus.RESOLVED, TicketStatus.CLOSED}:
            values["reopened_at"] = now
            values["reopen_count"] = ticket.reopen_count + 1
            values["resolved_at"] = None
            values["closed_at"] = None
            if ticket.conversation_id:
                values["active_conversation_lock"] = ticket.conversation_id
            action = "ticket.reopened"

        try:
            updated = self._atomic_bump_version(
                session, ticket=ticket, expected_version=expected_version, values=values
            )
        except IntegrityError as exc:
            session.rollback()
            raise ConflictError(
                "Another active ticket already exists for this conversation.",
                code="active_conversation_ticket_conflict",
            ) from exc
        session.add(
            TicketMessage(
                organization_id=organization_id,
                ticket_id=updated.id,
                author_user_id=actor.id,
                message_type=TicketMessageType.SYSTEM_EVENT.value,
                content=f"Status changed from {current.value} to {target_status.value}.",
                is_internal=False,
            )
        )
        self._audit.record(
            session,
            action=action,
            target_type="ticket",
            target_id=updated.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "from_status": current.value,
                "to_status": target_status.value,
                "reason": reason.strip()[:200],
            },
        )
        status_payload = {
            "ticket_id": updated.id,
            "ticket_number": updated.ticket_number,
            "from_status": current.value,
            "to_status": target_status.value,
        }
        enqueue_org_event(
            session,
            organization_id=organization_id,
            event_type="ticket.status_changed",
            payload=status_payload,
            idempotency_key=f"ticket.status_changed:{updated.id}:v{updated.version}",
        )
        if action in {"ticket.resolved", "ticket.closed", "ticket.reopened"}:
            enqueue_org_event(
                session,
                organization_id=organization_id,
                event_type=action,
                payload=status_payload,
                idempotency_key=f"{action}:{updated.id}:v{updated.version}",
            )
        session.flush()
        session.commit()
        return updated

    def update_priority(
        self,
        session: Session,
        *,
        organization_id: str,
        ticket_id: str,
        actor: User,
        priority: TicketPriority,
        reason: str = "",
        expected_version: int | None = None,
    ) -> Ticket:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        ticket = self.get_ticket(session, organization_id=organization_id, ticket_id=ticket_id)
        self._assert_not_closed(ticket)

        prev = ticket.priority
        updated = self._atomic_bump_version(
            session,
            ticket=ticket,
            expected_version=expected_version,
            values={"priority": priority.value, "last_modified_by_user_id": actor.id},
        )
        self._audit.record(
            session,
            action="ticket.priority_changed",
            target_type="ticket",
            target_id=updated.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "previous_priority": prev,
                "new_priority": priority.value,
                "reason": reason.strip()[:200],
            },
        )
        enqueue_org_event(
            session,
            organization_id=organization_id,
            event_type="ticket.priority_changed",
            payload={
                "ticket_id": updated.id,
                "ticket_number": updated.ticket_number,
                "previous_priority": prev,
                "new_priority": priority.value,
            },
            idempotency_key=f"ticket.priority_changed:{updated.id}:v{updated.version}",
        )
        session.flush()
        session.commit()
        return updated

    def update_category(
        self,
        session: Session,
        *,
        organization_id: str,
        ticket_id: str,
        actor: User,
        category: str,
        expected_version: int | None = None,
    ) -> Ticket:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        ticket = self.get_ticket(session, organization_id=organization_id, ticket_id=ticket_id)
        self._assert_not_closed(ticket)

        norm_cat = normalize_category(category)
        prev = ticket.category
        updated = self._atomic_bump_version(
            session,
            ticket=ticket,
            expected_version=expected_version,
            values={"category": norm_cat, "last_modified_by_user_id": actor.id},
        )
        self._audit.record(
            session,
            action="ticket.category_changed",
            target_type="ticket",
            target_id=updated.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"previous_category": prev, "new_category": norm_cat},
        )
        session.flush()
        session.commit()
        return updated

    def escalate_ticket(
        self,
        session: Session,
        *,
        organization_id: str,
        ticket_id: str,
        actor: User,
        reason: str,
        new_priority: TicketPriority = TicketPriority.HIGH,
        new_assignee_id: str | None = None,
        idempotency_key: str | None = None,
        expected_version: int | None = None,
    ) -> tuple[Ticket, TicketEscalation, bool]:
        """Escalate a ticket idempotently (enforces RBAC, lifecycle matrix & atomicity)."""
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        ticket = self.get_ticket(session, organization_id=organization_id, ticket_id=ticket_id)

        # Enforce assignment permission at the service boundary BEFORE any mutation or audit.
        if new_assignee_id is not None:
            self._require_actor_permission(
                session,
                organization_id=organization_id,
                actor=actor,
                permission=Permission.TICKET_ASSIGN,
            )

        # Enforce authoritative lifecycle policy (never silently reopen resolved/closed tickets).
        current = TicketStatus(ticket.status)
        if current == TicketStatus.CLOSED:
            raise ConflictError(
                "Closed tickets cannot be modified; reopen explicitly first.",
                code="ticket_closed",
            )
        if current == TicketStatus.RESOLVED:
            raise ConflictError(
                "Resolved tickets must be explicitly reopened before escalation.",
                code="ticket_resolved_requires_reopen",
            )

        if idempotency_key:
            existing = session.execute(
                select(TicketEscalation).where(
                    TicketEscalation.organization_id == organization_id,
                    TicketEscalation.ticket_id == ticket.id,
                    TicketEscalation.idempotency_key == idempotency_key,
                )
            ).scalar_one_or_none()
            if existing is not None:
                return ticket, existing, False

        target_status = TicketStatus.WAITING_FOR_INTERNAL_REVIEW
        if current != target_status and not is_valid_transition(current, target_status):
            raise ConflictError(
                f"Invalid ticket status transition: {current.value} -> {target_status.value}.",
                code="invalid_ticket_transition",
            )

        prev_priority = ticket.priority
        prev_assignee = ticket.assigned_to_user_id
        values: dict[str, Any] = {
            "priority": new_priority.value,
            "last_modified_by_user_id": actor.id,
        }
        if current != target_status:
            values["status"] = target_status.value
        if new_assignee_id is not None:
            self._validate_operator_assignee(
                session, organization_id=organization_id, assignee_user_id=new_assignee_id
            )
            values["assigned_to_user_id"] = new_assignee_id
            if ticket.first_assigned_at is None:
                values["first_assigned_at"] = _utc_now()

        updated = self._atomic_bump_version(
            session, ticket=ticket, expected_version=expected_version, values=values
        )
        esc = TicketEscalation(
            organization_id=organization_id,
            ticket_id=updated.id,
            escalated_by_user_id=actor.id,
            previous_priority=prev_priority,
            new_priority=new_priority.value,
            previous_assignee_id=prev_assignee,
            new_assignee_id=new_assignee_id or prev_assignee,
            reason=reason.strip(),
            idempotency_key=idempotency_key,
        )
        session.add(esc)
        if new_assignee_id is not None and new_assignee_id != prev_assignee:
            session.add(
                TicketAssignmentHistory(
                    organization_id=organization_id,
                    ticket_id=updated.id,
                    previous_assignee_id=prev_assignee,
                    new_assignee_id=new_assignee_id,
                    assigned_by_user_id=actor.id,
                    reason=f"Escalation: {reason.strip()[:200]}",
                )
            )
        session.add(
            TicketMessage(
                organization_id=organization_id,
                ticket_id=updated.id,
                author_user_id=actor.id,
                message_type=TicketMessageType.INTERNAL_NOTE.value,
                content=f"Escalated ({prev_priority} -> {new_priority.value}): {reason.strip()}",
                is_internal=True,
            )
        )
        self._audit.record(
            session,
            action="ticket.escalated",
            target_type="ticket",
            target_id=updated.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "previous_priority": prev_priority,
                "new_priority": new_priority.value,
                "previous_assignee_id": prev_assignee,
                "new_assignee_id": new_assignee_id or prev_assignee,
            },
        )
        try:
            session.flush()
            session.commit()
        except IntegrityError:
            session.rollback()
            apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
            if idempotency_key:
                winner = session.execute(
                    select(TicketEscalation).where(
                        TicketEscalation.organization_id == organization_id,
                        TicketEscalation.ticket_id == ticket_id,
                        TicketEscalation.idempotency_key == idempotency_key,
                    )
                ).scalar_one_or_none()
                if winner is not None:
                    refreshed = self.get_ticket(
                        session, organization_id=organization_id, ticket_id=ticket_id
                    )
                    return refreshed, winner, False
            raise
        return updated, esc, True

    def add_message(
        self,
        session: Session,
        *,
        organization_id: str,
        ticket_id: str,
        actor: User,
        content: str,
        message_type: TicketMessageType,
        mirror_to_conversation: bool = True,
    ) -> TicketMessage:
        """Persist a ticket reply or private internal note (internal notes NEVER leak)."""
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        ticket = self.get_ticket(session, organization_id=organization_id, ticket_id=ticket_id)
        if message_type != TicketMessageType.INTERNAL_NOTE:
            self._assert_not_closed(ticket)

        is_internal = message_type == TicketMessageType.INTERNAL_NOTE
        conv_msg_id: str | None = None

        # Only mirror customer-visible replies to the linked conversation.
        # Internal notes are NEVER written to conversation_messages.
        if (
            not is_internal
            and mirror_to_conversation
            and ticket.conversation_id is not None
            and message_type in {TicketMessageType.CUSTOMER_REPLY, TicketMessageType.OPERATOR_REPLY}
        ):
            conv_msg = ConversationMessage(
                organization_id=organization_id,
                conversation_id=ticket.conversation_id,
                role=(
                    MessageRole.CUSTOMER.value
                    if message_type == TicketMessageType.CUSTOMER_REPLY
                    else MessageRole.ASSISTANT.value
                ),
                content=content.strip(),
                is_internal=False,
            )
            session.add(conv_msg)
            session.flush()
            conv_msg_id = conv_msg.id

        msg = TicketMessage(
            organization_id=organization_id,
            ticket_id=ticket.id,
            author_user_id=actor.id,
            message_type=message_type.value,
            content=content.strip(),
            is_internal=is_internal,
            conversation_message_id=conv_msg_id,
        )
        session.add(msg)

        action = (
            "ticket.internal_note_added"
            if is_internal
            else (
                "ticket.operator_reply_added"
                if message_type == TicketMessageType.OPERATOR_REPLY
                else "ticket.customer_reply_added"
            )
        )
        self._audit.record(
            session,
            action=action,
            target_type="ticket",
            target_id=ticket.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"message_type": message_type.value, "is_internal": is_internal},
        )
        # SECURITY: internal notes MUST NOT be enqueued to external webhooks.
        if not is_internal:
            enqueue_org_event(
                session,
                organization_id=organization_id,
                event_type=action,
                payload={
                    "ticket_id": ticket.id,
                    "ticket_number": ticket.ticket_number,
                    "message_id": msg.id,
                    "message_type": message_type.value,
                },
                idempotency_key=f"{action}:{ticket.id}:{msg.id}",
            )
        session.flush()
        session.commit()
        org_event_bus.publish(
            organization_id=organization_id,
            event_type=action,
            payload={"ticket_id": ticket.id, "message_type": message_type.value},
            is_internal_only=is_internal,
        )
        return msg

    def assert_customer_owns_ticket(self, ticket: Ticket, user: User) -> None:
        if ticket.customer_user_id != user.id:
            raise ForbiddenError(
                "You do not have access to this ticket.",
                code="ticket_access_denied",
            )
