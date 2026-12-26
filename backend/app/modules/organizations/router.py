"""Organization, membership, invitation, and data-transfer policy API endpoints."""

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.types import MembershipStatus
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import User
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.models import Organization, OrganizationMembership
from app.modules.organizations.permissions import Permission
from app.modules.organizations.schemas import (
    AcceptInvitationRequest,
    CreateInvitationRequest,
    CreateOrganizationRequest,
    DataTransferEvaluationRequest,
    DataTransferEvaluationResponse,
    InvitationCreatedResponse,
    InvitationListResponse,
    InvitationResponse,
    MembershipListResponse,
    MembershipResponse,
    OrganizationListResponse,
    OrganizationResponse,
    TransferOwnershipRequest,
    UpdateDataTransferPolicyRequest,
    UpdateMembershipRoleRequest,
    UpdateOrganizationRequest,
)
from app.modules.organizations.service import OrganizationService

router = APIRouter(prefix="/organizations", tags=["organizations"])
invitations_router = APIRouter(prefix="/invitations", tags=["invitations"])


def _get_service(request: Request) -> OrganizationService:
    return OrganizationService(settings=request.app.state.settings)


def _to_org_response(org: Organization) -> OrganizationResponse:
    return OrganizationResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        status=org.status,
        data_transfer_policy=org.data_transfer_policy,
        settings=org.settings_json or {},
        deactivated_at=org.deactivated_at,
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


def _to_membership_response(membership: OrganizationMembership, user: User) -> MembershipResponse:
    return MembershipResponse(
        id=membership.id,
        organization_id=membership.organization_id,
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=membership.role,
        status=membership.status,
        invited_at=membership.invited_at,
        accepted_at=membership.accepted_at,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
    )


# ------------------------------------------------------------------
# Organizations
# ------------------------------------------------------------------
@router.post(
    "",
    response_model=OrganizationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new organization (creator becomes owner)",
)
def create_organization(
    payload: CreateOrganizationRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    org = _get_service(request).create_organization(
        db,
        creator=current_user,
        name=payload.name,
        slug=payload.slug,
        data_transfer_policy=payload.data_transfer_policy,
        restricted_data_categories=payload.restricted_data_categories,
        allow_redacted_cloud_fallback=payload.allow_redacted_cloud_fallback,
    )
    return _to_org_response(org)


@router.get(
    "",
    response_model=OrganizationListResponse,
    summary="List organizations accessible to the current user",
)
def list_organizations(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrganizationListResponse:
    items, total = _get_service(request).list_accessible_organizations(
        db, user=current_user, limit=limit, offset=offset
    )
    return OrganizationListResponse(
        items=[_to_org_response(org) for org in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{org_id}",
    response_model=OrganizationResponse,
    summary="Get organization details",
)
def get_organization(
    ctx: OrgAccessContext = Depends(
        require_org_permission(Permission.ORG_READ, allow_deactivated=True)
    ),
) -> OrganizationResponse:
    return _to_org_response(ctx.organization)


@router.patch(
    "/{org_id}",
    response_model=OrganizationResponse,
    summary="Update organization name or non-policy settings",
)
def update_organization(
    payload: UpdateOrganizationRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.ORG_UPDATE)),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    org = _get_service(request).update_organization(
        db,
        organization=ctx.organization,
        actor=ctx.user,
        name=payload.name,
        settings=payload.settings,
    )
    return _to_org_response(org)


@router.post(
    "/{org_id}/deactivate",
    response_model=OrganizationResponse,
    summary="Deactivate an organization",
)
def deactivate_organization(
    request: Request,
    ctx: OrgAccessContext = Depends(
        require_org_permission(Permission.ORG_DEACTIVATE, allow_deactivated=True)
    ),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    org = _get_service(request).deactivate_organization(
        db, organization=ctx.organization, actor=ctx.user
    )
    return _to_org_response(org)


@router.post(
    "/{org_id}/reactivate",
    response_model=OrganizationResponse,
    summary="Reactivate a deactivated organization",
)
def reactivate_organization(
    request: Request,
    ctx: OrgAccessContext = Depends(
        require_org_permission(Permission.ORG_REACTIVATE, allow_deactivated=True)
    ),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    org = _get_service(request).reactivate_organization(
        db, organization=ctx.organization, actor=ctx.user
    )
    return _to_org_response(org)


# ------------------------------------------------------------------
# Data-Transfer Policy
# ------------------------------------------------------------------
@router.put(
    "/{org_id}/policy",
    response_model=OrganizationResponse,
    summary="Update organization data-transfer policy",
)
def update_policy(
    payload: UpdateDataTransferPolicyRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.POLICY_UPDATE)),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    org = _get_service(request).update_data_transfer_policy(
        db,
        organization=ctx.organization,
        actor=ctx.user,
        policy=payload.data_transfer_policy,
        restricted_data_categories=payload.restricted_data_categories,
        allow_redacted_cloud_fallback=payload.allow_redacted_cloud_fallback,
    )
    return _to_org_response(org)


@router.post(
    "/{org_id}/policy/evaluate",
    response_model=DataTransferEvaluationResponse,
    summary="Evaluate whether data categories may be transmitted to cloud providers",
)
def evaluate_policy(
    payload: DataTransferEvaluationRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.POLICY_READ)),
) -> DataTransferEvaluationResponse:
    decision = _get_service(request).evaluate_data_transfer(
        organization=ctx.organization,
        data_categories=payload.data_categories,
    )
    return DataTransferEvaluationResponse(
        allow_cloud=decision.allow_cloud,
        requires_redaction=decision.requires_redaction,
        policy=decision.policy.value if decision.policy else None,
        reason=decision.reason,
        blocked_categories=list(decision.blocked_categories),
    )


# ------------------------------------------------------------------
# Memberships
# ------------------------------------------------------------------
@router.get(
    "/{org_id}/members",
    response_model=MembershipListResponse,
    summary="List organization members",
)
def list_members(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.MEMBER_READ)),
    db: Session = Depends(get_db),
) -> MembershipListResponse:
    rows, total = _get_service(request).list_members(
        db, organization_id=ctx.organization.id, limit=limit, offset=offset
    )
    return MembershipListResponse(
        items=[_to_membership_response(m, u) for m, u in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{org_id}/members/{membership_id}",
    response_model=MembershipResponse,
    summary="Get organization membership details",
)
def get_member(
    membership_id: str,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.MEMBER_READ)),
    db: Session = Depends(get_db),
) -> MembershipResponse:
    membership, user = _get_service(request).get_member(
        db, organization_id=ctx.organization.id, membership_id=membership_id
    )
    return _to_membership_response(membership, user)


@router.patch(
    "/{org_id}/members/{membership_id}/role",
    response_model=MembershipResponse,
    summary="Update a member's organization-scoped role",
)
def update_member_role(
    membership_id: str,
    payload: UpdateMembershipRoleRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.MEMBER_UPDATE_ROLE)),
    db: Session = Depends(get_db),
) -> MembershipResponse:
    membership, user = _get_service(request).update_membership_role(
        db,
        organization_id=ctx.organization.id,
        actor=ctx.user,
        actor_role=ctx.role,
        membership_id=membership_id,
        new_role=payload.role,
    )
    return _to_membership_response(membership, user)


@router.post(
    "/{org_id}/members/{membership_id}/suspend",
    response_model=MembershipResponse,
    summary="Suspend a membership",
)
def suspend_member(
    membership_id: str,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.MEMBER_SUSPEND)),
    db: Session = Depends(get_db),
) -> MembershipResponse:
    membership, user = _get_service(request).change_membership_status(
        db,
        organization_id=ctx.organization.id,
        actor=ctx.user,
        actor_role=ctx.role,
        membership_id=membership_id,
        new_status=MembershipStatus.SUSPENDED,
    )
    return _to_membership_response(membership, user)


@router.post(
    "/{org_id}/members/{membership_id}/revoke",
    response_model=MembershipResponse,
    summary="Revoke a membership",
)
def revoke_member(
    membership_id: str,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.MEMBER_REVOKE)),
    db: Session = Depends(get_db),
) -> MembershipResponse:
    membership, user = _get_service(request).change_membership_status(
        db,
        organization_id=ctx.organization.id,
        actor=ctx.user,
        actor_role=ctx.role,
        membership_id=membership_id,
        new_status=MembershipStatus.REVOKED,
    )
    return _to_membership_response(membership, user)


@router.post(
    "/{org_id}/transfer-ownership",
    response_model=MembershipResponse,
    summary="Transfer organization ownership to another active member",
)
def transfer_ownership(
    payload: TransferOwnershipRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.OWNERSHIP_TRANSFER)),
    db: Session = Depends(get_db),
) -> MembershipResponse:
    membership, user = _get_service(request).transfer_ownership(
        db,
        organization_id=ctx.organization.id,
        actor_membership=ctx.membership,
        actor=ctx.user,
        new_owner_user_id=payload.new_owner_user_id,
    )
    return _to_membership_response(membership, user)


# ------------------------------------------------------------------
# Invitations
# ------------------------------------------------------------------
@router.post(
    "/{org_id}/invitations",
    response_model=InvitationCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a secure organization invitation",
)
def create_invitation(
    payload: CreateInvitationRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INVITATION_CREATE)),
    db: Session = Depends(get_db),
) -> InvitationCreatedResponse:
    invitation, raw_token, email_sent = _get_service(request).create_invitation(
        db,
        organization=ctx.organization,
        actor=ctx.user,
        actor_role=ctx.role,
        email=str(payload.email),
        role=payload.role,
    )
    note = (
        "Invitation email dispatched."
        if email_sent
        else "Email delivery provider is not configured; deliver the invitation token out-of-band."
    )
    return InvitationCreatedResponse(
        invitation=InvitationResponse.model_validate(invitation, from_attributes=True),
        invitation_token=raw_token,
        email_sent=email_sent,
        delivery_note=note,
    )


@router.get(
    "/{org_id}/invitations",
    response_model=InvitationListResponse,
    summary="List organization invitations",
)
def list_invitations(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INVITATION_READ)),
    db: Session = Depends(get_db),
) -> InvitationListResponse:
    items, total = _get_service(request).list_invitations(
        db, organization_id=ctx.organization.id, limit=limit, offset=offset
    )
    return InvitationListResponse(
        items=[InvitationResponse.model_validate(i, from_attributes=True) for i in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{org_id}/invitations/{invitation_id}/revoke",
    response_model=InvitationResponse,
    summary="Revoke a pending invitation",
)
def revoke_invitation(
    invitation_id: str,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INVITATION_REVOKE)),
    db: Session = Depends(get_db),
) -> InvitationResponse:
    invitation = _get_service(request).revoke_invitation(
        db,
        organization_id=ctx.organization.id,
        actor=ctx.user,
        invitation_id=invitation_id,
    )
    return InvitationResponse.model_validate(invitation, from_attributes=True)


@invitations_router.post(
    "/accept",
    response_model=MembershipResponse,
    summary="Accept a pending organization invitation using its token",
)
def accept_invitation(
    payload: AcceptInvitationRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MembershipResponse:
    membership = _get_service(request).accept_invitation(
        db,
        raw_token=payload.token,
        accepting_user=current_user,
    )
    return _to_membership_response(membership, current_user)
