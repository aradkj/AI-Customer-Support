"""Organization-scoped authorization and tenant-context FastAPI dependencies."""

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Path
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import ForbiddenError, NotFoundError
from app.core.tenant import apply_db_tenant_context
from app.core.types import AuditOutcome, MembershipStatus, OrganizationStatus, OrgRole
from app.modules.audit.service import AuditService
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import User
from app.modules.organizations.models import Organization, OrganizationMembership
from app.modules.organizations.permissions import Permission, has_permission

_audit = AuditService()


@dataclass(frozen=True)
class OrgAccessContext:
    """Verified organization membership context derived from the database."""

    organization: Organization
    membership: OrganizationMembership
    user: User

    @property
    def role(self) -> OrgRole:
        return OrgRole(self.membership.role)


def _resolve_org_access(
    org_id: str,
    current_user: User,
    db: Session,
    *,
    allow_deactivated: bool = False,
) -> OrgAccessContext:
    """Verify the authenticated user holds an active membership in ``org_id``.

    Never trusts a client-supplied ``org_id`` as proof of authorization. Sets the
    PostgreSQL transaction-local RLS context only AFTER verifying membership.
    """
    # Temporarily bind target org_id for RLS-scoped lookup; user must still pass explicit check.
    apply_db_tenant_context(db, org_id=org_id, bypass_rls=False)

    org = db.get(Organization, org_id)
    if org is None:
        raise NotFoundError("Organization not found.", code="organization_not_found")

    membership = db.execute(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == org_id,
            OrganizationMembership.user_id == current_user.id,
        )
    ).scalar_one_or_none()

    if membership is None or membership.status != MembershipStatus.ACTIVE.value:
        _audit.record_and_commit(
            db,
            action="authz.org_access_denied",
            target_type="organization",
            target_id=org_id,
            organization_id=org_id,
            actor_user_id=current_user.id,
            actor_email=current_user.email,
            outcome=AuditOutcome.DENIED,
            metadata={"reason": "no_active_membership"},
        )
        # Re-apply RLS after commit since set_config(..., true) resets at transaction boundary.
        raise ForbiddenError(
            "You do not have active access to this organization.",
            code="organization_access_denied",
        )

    if not allow_deactivated and org.status != OrganizationStatus.ACTIVE.value:
        raise ForbiddenError(
            "This organization is deactivated.",
            code="organization_deactivated",
        )

    return OrgAccessContext(organization=org, membership=membership, user=current_user)


def require_org_permission(
    permission: Permission,
    *,
    allow_deactivated: bool = False,
) -> Callable[..., OrgAccessContext]:
    """Dependency factory enforcing active membership AND a specific RBAC permission."""

    def dependency(
        org_id: str = Path(..., min_length=1, max_length=36),
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> OrgAccessContext:
        ctx = _resolve_org_access(org_id, current_user, db, allow_deactivated=allow_deactivated)
        if not has_permission(ctx.role, permission):
            _audit.record_and_commit(
                db,
                action="authz.permission_denied",
                target_type="organization",
                target_id=org_id,
                organization_id=org_id,
                actor_user_id=current_user.id,
                actor_email=current_user.email,
                outcome=AuditOutcome.DENIED,
                metadata={"required_permission": permission.value, "role": ctx.role.value},
            )
            raise ForbiddenError(
                "You do not have permission to perform this action.",
                code="permission_denied",
                details={"required_permission": permission.value},
            )
        return ctx

    return dependency
