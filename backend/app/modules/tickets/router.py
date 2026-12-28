"""Customer and operator REST APIs for support tickets, assignments, escalations & notes."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import ForbiddenError, NotFoundError
from app.core.types import TicketMessageType, TicketPriority, TicketSource, TicketStatus
from app.modules.agent.models import Conversation
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission, has_permission
from app.modules.tickets.models import (
    Ticket,
    TicketAssignmentHistory,
    TicketEscalation,
    TicketMessage,
)
from app.modules.tickets.schemas import (
    AddTicketMessageRequest,
    AssignTicketRequest,
    CreateTicketRequest,
    EscalateTicketRequest,
    TicketAssignmentResponse,
    TicketEscalationResponse,
    TicketHistoryResponse,
    TicketListResponse,
    TicketMessageResponse,
    TicketReasonRequest,
    TicketResponse,
    TransitionStatusRequest,
    UnassignTicketRequest,
    UpdateCategoryRequest,
    UpdatePriorityRequest,
)
from app.modules.tickets.service import TicketService

router = APIRouter(prefix="/organizations/{org_id}/tickets", tags=["tickets"])


def _get_service() -> TicketService:
    return TicketService()


# ---- Customer-accessible routes (/my declared BEFORE /{ticket_id}) ----


@router.get(
    "/my",
    response_model=TicketListResponse,
    summary="List tickets belonging to the authenticated customer",
)
def list_my_tickets(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> TicketListResponse:
    base = select(Ticket).where(
        Ticket.organization_id == ctx.organization.id,
        Ticket.customer_user_id == ctx.user.id,
    )
    total = int(db.execute(select(func.count()).select_from(base.subquery())).scalar_one())
    rows = (
        db.execute(base.order_by(Ticket.updated_at.desc()).limit(limit).offset(offset))
        .scalars()
        .all()
    )
    return TicketListResponse(
        items=[TicketResponse.model_validate(r, from_attributes=True) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=TicketResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a customer-originated support ticket",
)
def create_ticket(
    payload: CreateTicketRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_CUSTOMER_WRITE)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    if payload.conversation_id is not None:
        conv = db.execute(
            select(Conversation).where(
                Conversation.id == payload.conversation_id,
                Conversation.organization_id == ctx.organization.id,
            )
        ).scalar_one_or_none()
        if conv is None:
            raise NotFoundError("Conversation not found.", code="conversation_not_found")

    ticket = _get_service().create_ticket(
        db,
        organization_id=ctx.organization.id,
        actor=ctx.user,
        subject=payload.subject,
        description=payload.description,
        priority=payload.priority,
        category=payload.category,
        source=TicketSource.CUSTOMER,
        conversation_id=payload.conversation_id,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


# ---- Operator queue listing ----


@router.get(
    "",
    response_model=TicketListResponse,
    summary="List organization tickets with filtering and pagination (operators only)",
)
def list_tickets(
    ticket_status: TicketStatus | None = Query(default=None, alias="status"),
    priority: TicketPriority | None = Query(default=None),
    category: str | None = Query(default=None, max_length=64),
    assigned_to_user_id: str | None = Query(default=None, max_length=36),
    unassigned: bool = Query(default=False),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_READ)),
    db: Session = Depends(get_db),
) -> TicketListResponse:
    query = select(Ticket).where(Ticket.organization_id == ctx.organization.id)
    if ticket_status is not None:
        query = query.where(Ticket.status == ticket_status.value)
    if priority is not None:
        query = query.where(Ticket.priority == priority.value)
    if category:
        query = query.where(Ticket.category == category.strip().lower())
    if unassigned:
        query = query.where(Ticket.assigned_to_user_id.is_(None))
    elif assigned_to_user_id:
        query = query.where(Ticket.assigned_to_user_id == assigned_to_user_id)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(
            or_(
                Ticket.subject.ilike(like),
                Ticket.ticket_number.ilike(like),
                Ticket.description.ilike(like),
            )
        )

    total = int(db.execute(select(func.count()).select_from(query.subquery())).scalar_one())
    rows = (
        db.execute(query.order_by(Ticket.updated_at.desc()).limit(limit).offset(offset))
        .scalars()
        .all()
    )
    return TicketListResponse(
        items=[TicketResponse.model_validate(r, from_attributes=True) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


# ---- Shared ticket retrieval & customer-visible message routes ----


@router.get(
    "/{ticket_id}",
    response_model=TicketResponse,
    summary="Retrieve ticket details (customer sees own; operators see org tickets)",
)
def get_ticket(
    ticket_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    svc = _get_service()
    ticket = svc.get_ticket(db, organization_id=ctx.organization.id, ticket_id=ticket_id)
    if not has_permission(ctx.role, Permission.TICKET_READ):
        svc.assert_customer_owns_ticket(ticket, ctx.user)
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.get(
    "/{ticket_id}/messages",
    response_model=list[TicketMessageResponse],
    summary="List customer-visible messages for a ticket (internal notes strictly excluded)",
)
def list_ticket_messages(
    ticket_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_CUSTOMER_READ)),
    db: Session = Depends(get_db),
) -> list[TicketMessageResponse]:
    svc = _get_service()
    ticket = svc.get_ticket(db, organization_id=ctx.organization.id, ticket_id=ticket_id)
    if not has_permission(ctx.role, Permission.TICKET_READ):
        svc.assert_customer_owns_ticket(ticket, ctx.user)
    msgs = (
        db.execute(
            select(TicketMessage)
            .where(
                TicketMessage.organization_id == ctx.organization.id,
                TicketMessage.ticket_id == ticket.id,
                TicketMessage.is_internal.is_(False),
            )
            .order_by(TicketMessage.created_at.asc())
        )
        .scalars()
        .all()
    )
    return [TicketMessageResponse.model_validate(m, from_attributes=True) for m in msgs]


@router.post(
    "/{ticket_id}/messages",
    response_model=TicketMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a customer-visible reply to a ticket",
)
def add_customer_message(
    ticket_id: str,
    payload: AddTicketMessageRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_CUSTOMER_WRITE)),
    db: Session = Depends(get_db),
) -> TicketMessageResponse:
    svc = _get_service()
    ticket = svc.get_ticket(db, organization_id=ctx.organization.id, ticket_id=ticket_id)
    if not has_permission(ctx.role, Permission.TICKET_MANAGE):
        svc.assert_customer_owns_ticket(ticket, ctx.user)
    msg = svc.add_message(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket.id,
        actor=ctx.user,
        content=payload.content,
        message_type=TicketMessageType.CUSTOMER_REPLY,
    )
    return TicketMessageResponse.model_validate(msg, from_attributes=True)


# ---- Operator workflow routes ----


@router.get(
    "/{ticket_id}/history",
    response_model=TicketHistoryResponse,
    summary="Retrieve full ticket history including private internal notes (operators only)",
)
def get_ticket_history(
    ticket_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_READ)),
    db: Session = Depends(get_db),
) -> TicketHistoryResponse:
    svc = _get_service()
    ticket = svc.get_ticket(db, organization_id=ctx.organization.id, ticket_id=ticket_id)
    msgs = (
        db.execute(
            select(TicketMessage)
            .where(
                TicketMessage.organization_id == ctx.organization.id,
                TicketMessage.ticket_id == ticket.id,
            )
            .order_by(TicketMessage.created_at.asc())
        )
        .scalars()
        .all()
    )
    assigns = (
        db.execute(
            select(TicketAssignmentHistory)
            .where(
                TicketAssignmentHistory.organization_id == ctx.organization.id,
                TicketAssignmentHistory.ticket_id == ticket.id,
            )
            .order_by(TicketAssignmentHistory.created_at.asc())
        )
        .scalars()
        .all()
    )
    escs = (
        db.execute(
            select(TicketEscalation)
            .where(
                TicketEscalation.organization_id == ctx.organization.id,
                TicketEscalation.ticket_id == ticket.id,
            )
            .order_by(TicketEscalation.created_at.asc())
        )
        .scalars()
        .all()
    )
    return TicketHistoryResponse(
        ticket=TicketResponse.model_validate(ticket, from_attributes=True),
        messages=[TicketMessageResponse.model_validate(m, from_attributes=True) for m in msgs],
        assignments=[
            TicketAssignmentResponse.model_validate(a, from_attributes=True) for a in assigns
        ],
        escalations=[
            TicketEscalationResponse.model_validate(e, from_attributes=True) for e in escs
        ],
    )


@router.post(
    "/{ticket_id}/assign",
    response_model=TicketResponse,
    summary="Assign or reassign a ticket to an eligible operator",
)
def assign_ticket(
    ticket_id: str,
    payload: AssignTicketRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_ASSIGN)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    ticket = _get_service().assign_ticket(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        assignee_user_id=payload.assignee_user_id,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.post(
    "/{ticket_id}/unassign",
    response_model=TicketResponse,
    summary="Unassign a ticket back to the unassigned queue",
)
def unassign_ticket(
    ticket_id: str,
    payload: UnassignTicketRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_ASSIGN)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    ticket = _get_service().unassign_ticket(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.post(
    "/{ticket_id}/status",
    response_model=TicketResponse,
    summary="Transition ticket status (enforces explicit transition matrix)",
)
def transition_status(
    ticket_id: str,
    payload: TransitionStatusRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_MANAGE)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    ticket = _get_service().transition_status(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        target_status=payload.status,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.patch(
    "/{ticket_id}/priority",
    response_model=TicketResponse,
    summary="Update ticket priority",
)
def update_priority(
    ticket_id: str,
    payload: UpdatePriorityRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_MANAGE)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    ticket = _get_service().update_priority(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        priority=payload.priority,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.patch(
    "/{ticket_id}/category",
    response_model=TicketResponse,
    summary="Update ticket category",
)
def update_category(
    ticket_id: str,
    payload: UpdateCategoryRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_MANAGE)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    ticket = _get_service().update_category(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        category=payload.category,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.post(
    "/{ticket_id}/escalate",
    response_model=TicketResponse,
    summary="Escalate a ticket idempotently",
)
def escalate_ticket(
    ticket_id: str,
    payload: EscalateTicketRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_ESCALATE)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    if payload.new_assignee_id is not None and not has_permission(
        ctx.role, Permission.TICKET_ASSIGN
    ):
        raise ForbiddenError(
            "Missing required permission: ticket:assign.",
            code="permission_denied",
        )
    ticket, _esc, _created = _get_service().escalate_ticket(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        reason=payload.reason,
        new_priority=payload.new_priority,
        new_assignee_id=payload.new_assignee_id,
        idempotency_key=payload.idempotency_key,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.post(
    "/{ticket_id}/internal-notes",
    response_model=TicketMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a private internal operator note (never visible to customers or AI history)",
)
def add_internal_note(
    ticket_id: str,
    payload: AddTicketMessageRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_MANAGE)),
    db: Session = Depends(get_db),
) -> TicketMessageResponse:
    msg = _get_service().add_message(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        content=payload.content,
        message_type=TicketMessageType.INTERNAL_NOTE,
        mirror_to_conversation=False,
    )
    return TicketMessageResponse.model_validate(msg, from_attributes=True)


@router.post(
    "/{ticket_id}/reply",
    response_model=TicketMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Send a customer-visible operator reply",
)
def add_operator_reply(
    ticket_id: str,
    payload: AddTicketMessageRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_MANAGE)),
    db: Session = Depends(get_db),
) -> TicketMessageResponse:
    msg = _get_service().add_message(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        content=payload.content,
        message_type=TicketMessageType.OPERATOR_REPLY,
        mirror_to_conversation=True,
    )
    return TicketMessageResponse.model_validate(msg, from_attributes=True)


@router.post(
    "/{ticket_id}/resolve",
    response_model=TicketResponse,
    summary="Resolve a ticket",
)
def resolve_ticket(
    ticket_id: str,
    payload: TicketReasonRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_MANAGE)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    ticket = _get_service().transition_status(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        target_status=TicketStatus.RESOLVED,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.post(
    "/{ticket_id}/close",
    response_model=TicketResponse,
    summary="Close a ticket",
)
def close_ticket(
    ticket_id: str,
    payload: TicketReasonRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_MANAGE)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    ticket = _get_service().transition_status(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket_id,
        actor=ctx.user,
        target_status=TicketStatus.CLOSED,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(ticket, from_attributes=True)


@router.post(
    "/{ticket_id}/reopen",
    response_model=TicketResponse,
    summary="Reopen a resolved or closed ticket",
)
def reopen_ticket(
    ticket_id: str,
    payload: TicketReasonRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.TICKET_CUSTOMER_WRITE)),
    db: Session = Depends(get_db),
) -> TicketResponse:
    svc = _get_service()
    ticket = svc.get_ticket(db, organization_id=ctx.organization.id, ticket_id=ticket_id)
    if not has_permission(ctx.role, Permission.TICKET_MANAGE):
        svc.assert_customer_owns_ticket(ticket, ctx.user)
    updated = svc.transition_status(
        db,
        organization_id=ctx.organization.id,
        ticket_id=ticket.id,
        actor=ctx.user,
        target_status=TicketStatus.OPEN,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    return TicketResponse.model_validate(updated, from_attributes=True)
