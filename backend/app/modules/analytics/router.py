"""SQL-aggregated organization analytics dashboard API (zero fabricated demo numbers)."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.documents.models import Document
from app.modules.knowledge.models import KnowledgeCollection
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission
from app.modules.providers.models import AIUsageEvent
from app.modules.tickets.models import Ticket, TicketEscalation
from app.modules.tickets.service import ACTIVE_TICKET_STATUSES

router = APIRouter(prefix="/organizations/{org_id}/analytics", tags=["analytics"])


class OperatorWorkloadItem(BaseModel):
    assignee_user_id: str | None
    ticket_count: int


class AnalyticsOverviewResponse(BaseModel):
    organization_id: str
    total_tickets: int
    open_unresolved_tickets: int
    total_escalations: int
    tickets_by_status: dict[str, int]
    tickets_by_priority: dict[str, int]
    tickets_by_category: dict[str, int]
    operator_workload: list[OperatorWorkloadItem]
    total_collections: int
    documents_by_status: dict[str, int]
    ai_total_requests: int
    ai_failed_requests: int
    ai_total_tokens: int
    ai_avg_latency_ms: float | None


@router.get(
    "/overview",
    response_model=AnalyticsOverviewResponse,
    summary="Real SQL-aggregated operational dashboard metrics for the organization",
)
def get_analytics_overview(
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.ANALYTICS_READ)),
    db: Session = Depends(get_db),
) -> AnalyticsOverviewResponse:
    org_id = ctx.organization.id

    def _grouped_counts(col) -> dict[str, int]:  # type: ignore[no-untyped-def]
        rows = db.execute(
            select(col, func.count()).where(Ticket.organization_id == org_id).group_by(col)
        ).all()
        return {str(k): int(v) for k, v in rows}

    by_status = _grouped_counts(Ticket.status)
    by_priority = _grouped_counts(Ticket.priority)
    by_category = _grouped_counts(Ticket.category)
    total_tickets = sum(by_status.values())
    open_unresolved = sum(by_status.get(s, 0) for s in ACTIVE_TICKET_STATUSES)

    total_escalations = int(
        db.execute(
            select(func.count(TicketEscalation.id)).where(
                TicketEscalation.organization_id == org_id
            )
        ).scalar_one()
    )

    workload_rows = db.execute(
        select(Ticket.assigned_to_user_id, func.count(Ticket.id))
        .where(Ticket.organization_id == org_id, Ticket.status.in_(tuple(ACTIVE_TICKET_STATUSES)))
        .group_by(Ticket.assigned_to_user_id)
    ).all()
    workload = [
        OperatorWorkloadItem(assignee_user_id=uid, ticket_count=int(cnt))
        for uid, cnt in workload_rows
    ]

    total_collections = int(
        db.execute(
            select(func.count(KnowledgeCollection.id)).where(
                KnowledgeCollection.organization_id == org_id
            )
        ).scalar_one()
    )
    doc_rows = db.execute(
        select(Document.status, func.count(Document.id))
        .where(Document.organization_id == org_id)
        .group_by(Document.status)
    ).all()
    docs_by_status = {str(k): int(v) for k, v in doc_rows}

    usage_row = db.execute(
        select(
            func.count(AIUsageEvent.id),
            func.coalesce(func.sum(AIUsageEvent.total_tokens), 0),
            func.avg(AIUsageEvent.latency_ms),
        ).where(AIUsageEvent.organization_id == org_id)
    ).one()
    ai_failed = int(
        db.execute(
            select(func.count(AIUsageEvent.id)).where(
                AIUsageEvent.organization_id == org_id,
                AIUsageEvent.success.is_(False),
            )
        ).scalar_one()
    )

    return AnalyticsOverviewResponse(
        organization_id=org_id,
        total_tickets=total_tickets,
        open_unresolved_tickets=open_unresolved,
        total_escalations=total_escalations,
        tickets_by_status=by_status,
        tickets_by_priority=by_priority,
        tickets_by_category=by_category,
        operator_workload=workload,
        total_collections=total_collections,
        documents_by_status=docs_by_status,
        ai_total_requests=int(usage_row[0] or 0),
        ai_failed_requests=ai_failed,
        ai_total_tokens=int(usage_row[1] or 0),
        ai_avg_latency_ms=round(float(usage_row[2]), 2) if usage_row[2] is not None else None,
    )
