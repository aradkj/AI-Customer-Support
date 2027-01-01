"""Organization-scoped conversations and single-agent support API endpoints."""

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import ForbiddenError, NotFoundError
from app.core.types import AuditOutcome, ConversationStatus
from app.modules.agent.models import AgentExecution, Conversation, ConversationMessage
from app.modules.agent.schemas import (
    AgentExecutionResponse,
    ConversationResponse,
    CreateConversationRequest,
    MessageResponse,
    SendMessageRequest,
    SendMessageResponse,
)
from app.modules.agent.service import SupportAgentService
from app.modules.audit.service import AuditService
from app.modules.knowledge.models import KnowledgeCollection
from app.modules.knowledge.retrieval import HybridRetrievalService
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission, has_permission
from app.modules.providers.router_service import ModelRouterService

router = APIRouter(prefix="/organizations/{org_id}/conversations", tags=["agent"])
_audit = AuditService()


def _get_agent_service(request: Request) -> SupportAgentService:
    settings = request.app.state.settings
    retrieval = HybridRetrievalService(
        settings=settings,
        embedding_provider=request.app.state.embedding_provider,
    )
    router_svc = ModelRouterService(
        registry=request.app.state.provider_registry,
        max_retries=settings.provider_max_retries,
    )
    return SupportAgentService(
        settings=settings,
        retrieval_service=retrieval,
        router_service=router_svc,
    )


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a customer support conversation",
)
def create_conversation(
    payload: CreateConversationRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.RETRIEVAL_QUERY)),
    db: Session = Depends(get_db),
) -> ConversationResponse:
    if payload.collection_id is not None:
        col = db.execute(
            select(KnowledgeCollection).where(
                KnowledgeCollection.id == payload.collection_id,
                KnowledgeCollection.organization_id == ctx.organization.id,
            )
        ).scalar_one_or_none()
        if col is None:
            raise NotFoundError("Collection not found.", code="collection_not_found")

    conv = Conversation(
        organization_id=ctx.organization.id,
        owner_user_id=ctx.user.id,
        collection_id=payload.collection_id,
        subject=payload.subject.strip(),
        language=payload.language.strip().lower(),
        status=ConversationStatus.OPEN.value,
    )
    db.add(conv)
    db.flush()
    db.commit()
    return ConversationResponse.model_validate(conv, from_attributes=True)


@router.get(
    "",
    response_model=list[ConversationResponse],
    summary="List conversations in the organization",
)
def list_conversations(
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.RETRIEVAL_QUERY)),
    db: Session = Depends(get_db),
) -> list[ConversationResponse]:
    rows = (
        db.execute(
            select(Conversation)
            .where(Conversation.organization_id == ctx.organization.id)
            .order_by(Conversation.updated_at.desc())
        )
        .scalars()
        .all()
    )
    return [ConversationResponse.model_validate(r, from_attributes=True) for r in rows]


@router.get(
    "/{conversation_id}",
    response_model=ConversationResponse,
    summary="Get conversation details",
)
def get_conversation(
    conversation_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.RETRIEVAL_QUERY)),
    db: Session = Depends(get_db),
) -> ConversationResponse:
    conv = db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if conv is None:
        raise NotFoundError("Conversation not found.", code="conversation_not_found")
    return ConversationResponse.model_validate(conv, from_attributes=True)


@router.get(
    "/{conversation_id}/messages",
    response_model=list[MessageResponse],
    summary="List customer-visible messages in a conversation (internal notes excluded)",
)
def list_messages(
    conversation_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.RETRIEVAL_QUERY)),
    db: Session = Depends(get_db),
) -> list[MessageResponse]:
    conv = db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if conv is None:
        raise NotFoundError("Conversation not found.", code="conversation_not_found")
    msgs = (
        db.execute(
            select(ConversationMessage)
            .where(
                ConversationMessage.organization_id == ctx.organization.id,
                ConversationMessage.conversation_id == conv.id,
                ConversationMessage.is_internal.is_(False),
            )
            .order_by(ConversationMessage.created_at.asc())
        )
        .scalars()
        .all()
    )
    return [MessageResponse.model_validate(m, from_attributes=True) for m in msgs]


@router.post(
    "/{conversation_id}/messages",
    response_model=SendMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a customer message to the evidence-grounded support agent",
)
def send_message(
    conversation_id: str,
    payload: SendMessageRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.RETRIEVAL_QUERY)),
    db: Session = Depends(get_db),
) -> SendMessageResponse:
    conv = db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if conv is None:
        raise NotFoundError("Conversation not found.", code="conversation_not_found")

    cust_msg, asst_msg, execution, handoff = _get_agent_service(
        request
    ).handle_customer_message_with_handoff(
        db,
        organization=ctx.organization,
        conversation=conv,
        actor=ctx.user,
        message_text=payload.message,
    )
    return SendMessageResponse(
        customer_message=MessageResponse.model_validate(cust_msg, from_attributes=True),
        assistant_message=MessageResponse.model_validate(asst_msg, from_attributes=True),
        execution=AgentExecutionResponse.model_validate(execution, from_attributes=True),
        handoff_ticket_id=handoff.get("handoff_ticket_id"),  # type: ignore[arg-type]
        handoff_ticket_number=handoff.get("handoff_ticket_number"),  # type: ignore[arg-type]
        handoff_ticket_created=bool(handoff.get("handoff_ticket_created", False)),
        ticket_creation_status=handoff.get("ticket_creation_status"),  # type: ignore[arg-type]
    )


@router.post(
    "/{conversation_id}/close",
    response_model=ConversationResponse,
    summary="Close a conversation (owner or support operator)",
)
def close_conversation(
    conversation_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.RETRIEVAL_QUERY)),
    db: Session = Depends(get_db),
) -> ConversationResponse:
    conv = db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if conv is None:
        raise NotFoundError("Conversation not found.", code="conversation_not_found")
    if conv.owner_user_id != ctx.user.id and not has_permission(ctx.role, Permission.TICKET_MANAGE):
        raise ForbiddenError(
            "Only the conversation owner or a support operator may close this conversation.",
            code="conversation_access_denied",
        )
    conv.status = ConversationStatus.CLOSED.value
    _audit.record(
        db,
        action="conversation.closed",
        target_type="conversation",
        target_id=conv.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
    )
    db.flush()
    db.commit()
    return ConversationResponse.model_validate(conv, from_attributes=True)


@router.post(
    "/{conversation_id}/reopen",
    response_model=ConversationResponse,
    summary="Reopen a closed conversation (owner or support operator)",
)
def reopen_conversation(
    conversation_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.RETRIEVAL_QUERY)),
    db: Session = Depends(get_db),
) -> ConversationResponse:
    conv = db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if conv is None:
        raise NotFoundError("Conversation not found.", code="conversation_not_found")
    if conv.owner_user_id != ctx.user.id and not has_permission(ctx.role, Permission.TICKET_MANAGE):
        raise ForbiddenError(
            "Only the conversation owner or a support operator may reopen this conversation.",
            code="conversation_access_denied",
        )
    conv.status = ConversationStatus.OPEN.value
    _audit.record(
        db,
        action="conversation.reopened",
        target_type="conversation",
        target_id=conv.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
    )
    db.flush()
    db.commit()
    return ConversationResponse.model_validate(conv, from_attributes=True)


@router.get(
    "/{conversation_id}/executions",
    response_model=list[AgentExecutionResponse],
    summary="List operational agent execution records for a conversation",
)
def list_executions(
    conversation_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.AUDIT_READ)),
    db: Session = Depends(get_db),
) -> list[AgentExecutionResponse]:
    conv = db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if conv is None:
        raise NotFoundError("Conversation not found.", code="conversation_not_found")
    rows = (
        db.execute(
            select(AgentExecution)
            .where(
                AgentExecution.organization_id == ctx.organization.id,
                AgentExecution.conversation_id == conv.id,
            )
            .order_by(AgentExecution.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [AgentExecutionResponse.model_validate(r, from_attributes=True) for r in rows]
