"""Organization-scoped audit event query endpoints."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.audit.schemas import AuditEventListResponse, AuditEventResponse
from app.modules.audit.service import AuditService
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission

router = APIRouter(prefix="/organizations", tags=["audit"])


@router.get(
    "/{org_id}/audit-events",
    response_model=AuditEventListResponse,
    summary="List audit events scoped to the organization",
)
def list_audit_events(
    action: str | None = Query(default=None, max_length=120),
    outcome: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(
        require_org_permission(Permission.AUDIT_READ, allow_deactivated=True)
    ),
    db: Session = Depends(get_db),
) -> AuditEventListResponse:
    items, total = AuditService().list_for_organization(
        db,
        organization_id=ctx.organization.id,
        action=action,
        outcome=outcome,
        limit=limit,
        offset=offset,
    )
    return AuditEventListResponse(
        items=[
            AuditEventResponse(
                id=e.id,
                organization_id=e.organization_id,
                actor_user_id=e.actor_user_id,
                actor_email=e.actor_email,
                action=e.action,
                target_type=e.target_type,
                target_id=e.target_id,
                outcome=e.outcome,
                request_id=e.request_id,
                metadata=e.metadata_json or {},
                created_at=e.created_at,
            )
            for e in items
        ],
        total=total,
        limit=limit,
        offset=offset,
    )
