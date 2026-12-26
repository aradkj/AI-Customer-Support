"""Organization, membership, invitation, and data-transfer policy business logic."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
)
from app.core.security import generate_opaque_token, hash_token
from app.core.tenant import apply_db_tenant_context
from app.core.types import (
    AuditOutcome,
    DataCategory,
    DataTransferPolicy,
    InvitationStatus,
    MembershipStatus,
    OrganizationStatus,
    OrgRole,
)
from app.modules.audit.service import AuditService
from app.modules.auth.email import EmailSender, UnconfiguredEmailSender
from app.modules.auth.models import User
from app.modules.organizations.models import (
    Organization,
    OrganizationInvitation,
    OrganizationMembership,
)
from app.modules.organizations.permissions import can_assign_role, can_manage_role
from app.modules.organizations.policy import (
    DataTransferDecision,
    DataTransferPolicyEvaluator,
    parse_policy_config,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


class OrganizationService:
    """Service layer for multi-tenant organization lifecycle and RBAC enforcement."""

    def __init__(
        self,
        settings: Settings,
        audit_service: AuditService | None = None,
        email_sender: EmailSender | None = None,
        policy_evaluator: DataTransferPolicyEvaluator | None = None,
    ) -> None:
        self._settings = settings
        self._audit = audit_service or AuditService()
        self._email_sender = email_sender or UnconfiguredEmailSender()
        self._policy_evaluator = policy_evaluator or DataTransferPolicyEvaluator()

    # ------------------------------------------------------------------
    # Organization CRUD & Lifecycle
    # ------------------------------------------------------------------
    def create_organization(
        self,
        session: Session,
        *,
        creator: User,
        name: str,
        slug: str,
        data_transfer_policy: DataTransferPolicy,
        restricted_data_categories: list[DataCategory],
        allow_redacted_cloud_fallback: bool,
    ) -> Organization:
        normalized_slug = slug.strip().lower()
        # Global slug uniqueness check runs before the new org ID exists.
        apply_db_tenant_context(session, org_id="", bypass_rls=True)
        existing = session.execute(
            select(Organization).where(Organization.slug == normalized_slug)
        ).scalar_one_or_none()
        if existing is not None:
            raise ConflictError("An organization with this slug already exists.", code="slug_taken")

        if (
            data_transfer_policy == DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS
            and not restricted_data_categories
        ):
            raise ValidationAppError(
                "HYBRID_WITH_DATA_RESTRICTIONS requires at least one restricted data category."
            )

        now = _utc_now()
        org = Organization(
            name=name.strip(),
            slug=normalized_slug,
            status=OrganizationStatus.ACTIVE.value,
            data_transfer_policy=data_transfer_policy.value,
            settings_json={
                "restricted_data_categories": [c.value for c in restricted_data_categories],
                "allow_redacted_cloud_fallback": allow_redacted_cloud_fallback,
            },
        )
        # On PostgreSQL with RLS enabled, bind the new org context or bypass during creation.
        apply_db_tenant_context(session, org_id=org.id, bypass_rls=True)
        session.add(org)
        session.flush()

        membership = OrganizationMembership(
            organization_id=org.id,
            user_id=creator.id,
            role=OrgRole.OWNER.value,
            status=MembershipStatus.ACTIVE.value,
            accepted_at=now,
        )
        session.add(membership)
        self._audit.record(
            session,
            action="organization.created",
            target_type="organization",
            target_id=org.id,
            organization_id=org.id,
            actor_user_id=creator.id,
            actor_email=creator.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"slug": org.slug, "data_transfer_policy": org.data_transfer_policy},
        )
        session.commit()
        session.refresh(org)
        return org

    def list_accessible_organizations(
        self,
        session: Session,
        *,
        user: User,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Organization], int]:
        # Listing organizations the caller belongs to legitimately spans orgs.
        apply_db_tenant_context(session, org_id="", bypass_rls=True)
        base_filter = (
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.status == MembershipStatus.ACTIVE.value,
        )
        total = int(
            session.execute(
                select(func.count(Organization.id))
                .join(
                    OrganizationMembership,
                    OrganizationMembership.organization_id == Organization.id,
                )
                .where(*base_filter)
            ).scalar_one()
        )
        items = list(
            session.execute(
                select(Organization)
                .join(
                    OrganizationMembership,
                    OrganizationMembership.organization_id == Organization.id,
                )
                .where(*base_filter)
                .order_by(Organization.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return items, total

    def update_organization(
        self,
        session: Session,
        *,
        organization: Organization,
        actor: User,
        name: str | None,
        settings: dict[str, Any] | None,
    ) -> Organization:
        changed: dict[str, Any] = {}
        if name is not None:
            organization.name = name.strip()
            changed["name"] = organization.name
        if settings is not None:
            # Do not allow overwriting policy restriction keys through generic settings patch.
            protected_keys = {"restricted_data_categories", "allow_redacted_cloud_fallback"}
            merged = dict(organization.settings_json or {})
            for key, value in settings.items():
                if key in protected_keys:
                    raise ValidationAppError(
                        f"Use the data-transfer policy endpoint to modify '{key}'."
                    )
                merged[key] = value
            organization.settings_json = merged
            changed["settings_keys"] = sorted(settings.keys())

        self._audit.record(
            session,
            action="organization.updated",
            target_type="organization",
            target_id=organization.id,
            organization_id=organization.id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata=changed,
        )
        session.commit()
        session.refresh(organization)
        return organization

    def deactivate_organization(
        self,
        session: Session,
        *,
        organization: Organization,
        actor: User,
    ) -> Organization:
        if organization.status == OrganizationStatus.DEACTIVATED.value:
            return organization
        organization.status = OrganizationStatus.DEACTIVATED.value
        organization.deactivated_at = _utc_now()
        self._audit.record(
            session,
            action="organization.deactivated",
            target_type="organization",
            target_id=organization.id,
            organization_id=organization.id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
        )
        session.commit()
        session.refresh(organization)
        return organization

    def reactivate_organization(
        self,
        session: Session,
        *,
        organization: Organization,
        actor: User,
    ) -> Organization:
        if organization.status == OrganizationStatus.ACTIVE.value:
            return organization
        organization.status = OrganizationStatus.ACTIVE.value
        organization.deactivated_at = None
        self._audit.record(
            session,
            action="organization.reactivated",
            target_type="organization",
            target_id=organization.id,
            organization_id=organization.id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
        )
        session.commit()
        session.refresh(organization)
        return organization

    # ------------------------------------------------------------------
    # Data-Transfer Policy
    # ------------------------------------------------------------------
    def update_data_transfer_policy(
        self,
        session: Session,
        *,
        organization: Organization,
        actor: User,
        policy: DataTransferPolicy,
        restricted_data_categories: list[DataCategory],
        allow_redacted_cloud_fallback: bool,
    ) -> Organization:
        if (
            policy == DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS
            and not restricted_data_categories
        ):
            raise ValidationAppError(
                "HYBRID_WITH_DATA_RESTRICTIONS requires at least one restricted data category."
            )

        previous_policy = organization.data_transfer_policy
        merged = dict(organization.settings_json or {})
        merged["restricted_data_categories"] = sorted({c.value for c in restricted_data_categories})
        merged["allow_redacted_cloud_fallback"] = allow_redacted_cloud_fallback

        organization.data_transfer_policy = policy.value
        organization.settings_json = merged
        self._audit.record(
            session,
            action="organization.policy_updated",
            target_type="organization",
            target_id=organization.id,
            organization_id=organization.id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "previous_policy": previous_policy,
                "new_policy": policy.value,
                "restricted_data_categories": merged["restricted_data_categories"],
                "allow_redacted_cloud_fallback": allow_redacted_cloud_fallback,
            },
        )
        session.commit()
        session.refresh(organization)
        return organization

    def evaluate_data_transfer(
        self,
        *,
        organization: Organization,
        data_categories: list[DataCategory],
        platform_max_cloud_allowed: bool = True,
    ) -> DataTransferDecision:
        config = parse_policy_config(
            organization.data_transfer_policy,
            organization.settings_json,
            platform_max_cloud_allowed=platform_max_cloud_allowed,
        )
        return self._policy_evaluator.evaluate(config, data_categories=frozenset(data_categories))

    # ------------------------------------------------------------------
    # Memberships & Ownership Transfer
    # ------------------------------------------------------------------
    def list_members(
        self,
        session: Session,
        *,
        organization_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[OrganizationMembership, User]], int]:
        total = int(
            session.execute(
                select(func.count(OrganizationMembership.id)).where(
                    OrganizationMembership.organization_id == organization_id
                )
            ).scalar_one()
        )
        rows = list(
            session.execute(
                select(OrganizationMembership, User)
                .join(User, User.id == OrganizationMembership.user_id)
                .where(OrganizationMembership.organization_id == organization_id)
                .order_by(OrganizationMembership.created_at.asc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return [(m, u) for m, u in rows], total

    def get_member(
        self,
        session: Session,
        *,
        organization_id: str,
        membership_id: str,
    ) -> tuple[OrganizationMembership, User]:
        row = session.execute(
            select(OrganizationMembership, User)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(
                OrganizationMembership.id == membership_id,
                OrganizationMembership.organization_id == organization_id,
            )
        ).one_or_none()
        if row is None:
            raise NotFoundError("Membership not found.", code="membership_not_found")
        return row[0], row[1]

    def _active_owner_count(self, session: Session, *, organization_id: str) -> int:
        return int(
            session.execute(
                select(func.count(OrganizationMembership.id)).where(
                    OrganizationMembership.organization_id == organization_id,
                    OrganizationMembership.role == OrgRole.OWNER.value,
                    OrganizationMembership.status == MembershipStatus.ACTIVE.value,
                )
            ).scalar_one()
        )

    def update_membership_role(
        self,
        session: Session,
        *,
        organization_id: str,
        actor: User,
        actor_role: OrgRole,
        membership_id: str,
        new_role: OrgRole,
    ) -> tuple[OrganizationMembership, User]:
        membership, target_user = self.get_member(
            session, organization_id=organization_id, membership_id=membership_id
        )
        target_role = OrgRole(membership.role)

        if membership.user_id == actor.id and new_role != actor_role:
            raise ForbiddenError("You cannot change your own role.", code="self_role_change_denied")
        if not can_manage_role(actor_role, target_role):
            raise ForbiddenError(
                "You cannot modify a member with equal or higher role.",
                code="insufficient_role_rank",
            )
        if not can_assign_role(actor_role, new_role):
            raise ForbiddenError(
                "You are not permitted to assign this role.",
                code="role_assignment_denied",
            )
        if (
            target_role == OrgRole.OWNER
            and new_role != OrgRole.OWNER
            and self._active_owner_count(session, organization_id=organization_id) <= 1
        ):
            raise ConflictError(
                "Cannot demote the last active owner. Transfer ownership first.",
                code="last_owner_protected",
            )

        previous_role = membership.role
        membership.role = new_role.value
        self._audit.record(
            session,
            action="membership.role_updated",
            target_type="membership",
            target_id=membership.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "target_user_id": target_user.id,
                "previous_role": previous_role,
                "new_role": new_role.value,
            },
        )
        session.commit()
        session.refresh(membership)
        return membership, target_user

    def change_membership_status(
        self,
        session: Session,
        *,
        organization_id: str,
        actor: User,
        actor_role: OrgRole,
        membership_id: str,
        new_status: MembershipStatus,
    ) -> tuple[OrganizationMembership, User]:
        membership, target_user = self.get_member(
            session, organization_id=organization_id, membership_id=membership_id
        )
        target_role = OrgRole(membership.role)

        if not can_manage_role(actor_role, target_role):
            raise ForbiddenError(
                "You cannot modify a member with equal or higher role.",
                code="insufficient_role_rank",
            )
        if (
            target_role == OrgRole.OWNER
            and new_status != MembershipStatus.ACTIVE
            and self._active_owner_count(session, organization_id=organization_id) <= 1
        ):
            raise ConflictError(
                "Cannot suspend or revoke the last active owner. Transfer ownership first.",
                code="last_owner_protected",
            )

        previous_status = membership.status
        membership.status = new_status.value
        self._audit.record(
            session,
            action=f"membership.{new_status.value}",
            target_type="membership",
            target_id=membership.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "target_user_id": target_user.id,
                "previous_status": previous_status,
                "new_status": new_status.value,
            },
        )
        session.commit()
        session.refresh(membership)
        return membership, target_user

    def transfer_ownership(
        self,
        session: Session,
        *,
        organization_id: str,
        actor_membership: OrganizationMembership,
        actor: User,
        new_owner_user_id: str,
    ) -> tuple[OrganizationMembership, User]:
        if actor_membership.user_id == new_owner_user_id:
            raise ValidationAppError("You are already an owner of this organization.")

        target_row = session.execute(
            select(OrganizationMembership, User)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(
                OrganizationMembership.organization_id == organization_id,
                OrganizationMembership.user_id == new_owner_user_id,
                OrganizationMembership.status == MembershipStatus.ACTIVE.value,
            )
        ).one_or_none()
        if target_row is None:
            raise NotFoundError(
                "Target user must be an active member of this organization.",
                code="target_membership_not_found",
            )

        target_membership, target_user = target_row
        target_membership.role = OrgRole.OWNER.value
        actor_membership.role = OrgRole.ORG_ADMIN.value

        self._audit.record(
            session,
            action="organization.ownership_transferred",
            target_type="organization",
            target_id=organization_id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "previous_owner_user_id": actor.id,
                "new_owner_user_id": target_user.id,
            },
        )
        session.commit()
        session.refresh(target_membership)
        return target_membership, target_user

    # ------------------------------------------------------------------
    # Invitations
    # ------------------------------------------------------------------
    def create_invitation(
        self,
        session: Session,
        *,
        organization: Organization,
        actor: User,
        actor_role: OrgRole,
        email: str,
        role: OrgRole,
    ) -> tuple[OrganizationInvitation, str, bool]:
        if not can_assign_role(actor_role, role):
            raise ForbiddenError(
                "You are not permitted to invite a user with this role.",
                code="role_assignment_denied",
            )

        normalized_email = email.strip().lower()
        now = _utc_now()

        # Check if already an active member.
        existing_member = session.execute(
            select(OrganizationMembership)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(
                OrganizationMembership.organization_id == organization.id,
                User.email == normalized_email,
                OrganizationMembership.status == MembershipStatus.ACTIVE.value,
            )
        ).scalar_one_or_none()
        if existing_member is not None:
            raise ConflictError(
                "User is already an active member of this organization.",
                code="already_a_member",
            )

        # Reject duplicate active pending invitation.
        existing_pending = session.execute(
            select(OrganizationInvitation).where(
                OrganizationInvitation.organization_id == organization.id,
                OrganizationInvitation.email == normalized_email,
                OrganizationInvitation.status == InvitationStatus.PENDING.value,
            )
        ).scalar_one_or_none()
        if existing_pending is not None:
            if _ensure_aware(existing_pending.expires_at) <= now:
                existing_pending.status = InvitationStatus.EXPIRED.value
            else:
                raise ConflictError(
                    "A pending invitation already exists for this email.",
                    code="invitation_already_exists",
                )

        raw_token = generate_opaque_token(32)
        invitation = OrganizationInvitation(
            organization_id=organization.id,
            email=normalized_email,
            role=role.value,
            token_hash=hash_token(raw_token),
            status=InvitationStatus.PENDING.value,
            invited_by_user_id=actor.id,
            expires_at=now + timedelta(hours=self._settings.invitation_expire_hours),
        )
        session.add(invitation)
        session.flush()
        self._audit.record(
            session,
            action="invitation.created",
            target_type="invitation",
            target_id=invitation.id,
            organization_id=organization.id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"invitee_email": normalized_email, "role": role.value},
        )
        session.commit()
        session.refresh(invitation)

        email_sent = self._email_sender.send_invitation(
            recipient=normalized_email,
            organization_name=organization.name,
            role=role.value,
        )
        return invitation, raw_token, email_sent

    def list_invitations(
        self,
        session: Session,
        *,
        organization_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[OrganizationInvitation], int]:
        total = int(
            session.execute(
                select(func.count(OrganizationInvitation.id)).where(
                    OrganizationInvitation.organization_id == organization_id
                )
            ).scalar_one()
        )
        items = list(
            session.execute(
                select(OrganizationInvitation)
                .where(OrganizationInvitation.organization_id == organization_id)
                .order_by(OrganizationInvitation.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return items, total

    def revoke_invitation(
        self,
        session: Session,
        *,
        organization_id: str,
        actor: User,
        invitation_id: str,
    ) -> OrganizationInvitation:
        invitation = session.execute(
            select(OrganizationInvitation).where(
                OrganizationInvitation.id == invitation_id,
                OrganizationInvitation.organization_id == organization_id,
            )
        ).scalar_one_or_none()
        if invitation is None:
            raise NotFoundError("Invitation not found.", code="invitation_not_found")
        if invitation.status != InvitationStatus.PENDING.value:
            raise ConflictError(
                f"Cannot revoke an invitation with status '{invitation.status}'.",
                code="invalid_invitation_state",
            )

        invitation.status = InvitationStatus.REVOKED.value
        invitation.revoked_at = _utc_now()
        self._audit.record(
            session,
            action="invitation.revoked",
            target_type="invitation",
            target_id=invitation.id,
            organization_id=organization_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"invitee_email": invitation.email},
        )
        session.commit()
        session.refresh(invitation)
        return invitation

    def accept_invitation(
        self,
        session: Session,
        *,
        raw_token: str,
        accepting_user: User,
    ) -> OrganizationMembership:
        digest = hash_token(raw_token)
        # Lookup by globally unique hashed token requires RLS lookup scope.
        apply_db_tenant_context(session, org_id="", bypass_rls=True)
        invitation = session.execute(
            select(OrganizationInvitation).where(OrganizationInvitation.token_hash == digest)
        ).scalar_one_or_none()
        if invitation is None:
            raise NotFoundError("Invitation token is invalid.", code="invitation_not_found")

        # Immediately scope transaction context to the invitation's organization.
        apply_db_tenant_context(session, org_id=invitation.organization_id, bypass_rls=False)

        now = _utc_now()
        if invitation.status != InvitationStatus.PENDING.value:
            raise ConflictError(
                f"Invitation is no longer valid (status: {invitation.status}).",
                code="invalid_invitation_state",
            )
        if _ensure_aware(invitation.expires_at) <= now:
            invitation.status = InvitationStatus.EXPIRED.value
            session.commit()
            raise ConflictError("Invitation has expired.", code="invitation_expired")
        if invitation.email.lower() != accepting_user.email.lower():
            self._audit.record_and_commit(
                session,
                action="invitation.accept_denied",
                target_type="invitation",
                target_id=invitation.id,
                organization_id=invitation.organization_id,
                actor_user_id=accepting_user.id,
                actor_email=accepting_user.email,
                outcome=AuditOutcome.DENIED,
                metadata={"reason": "email_mismatch"},
            )
            raise ForbiddenError(
                "This invitation was issued for a different email address.",
                code="invitation_email_mismatch",
            )

        org = session.get(Organization, invitation.organization_id)
        if org is None or org.status != OrganizationStatus.ACTIVE.value:
            raise ForbiddenError("Organization is not active.", code="organization_deactivated")

        existing = session.execute(
            select(OrganizationMembership).where(
                OrganizationMembership.organization_id == invitation.organization_id,
                OrganizationMembership.user_id == accepting_user.id,
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.status == MembershipStatus.ACTIVE.value:
                raise ConflictError("You are already an active member.", code="already_a_member")
            existing.role = invitation.role
            existing.status = MembershipStatus.ACTIVE.value
            existing.accepted_at = now
            membership = existing
        else:
            membership = OrganizationMembership(
                organization_id=invitation.organization_id,
                user_id=accepting_user.id,
                role=invitation.role,
                status=MembershipStatus.ACTIVE.value,
                invited_at=invitation.created_at,
                accepted_at=now,
            )
            session.add(membership)
            session.flush()

        invitation.status = InvitationStatus.ACCEPTED.value
        invitation.accepted_by_user_id = accepting_user.id
        invitation.accepted_at = now
        self._audit.record(
            session,
            action="invitation.accepted",
            target_type="invitation",
            target_id=invitation.id,
            organization_id=invitation.organization_id,
            actor_user_id=accepting_user.id,
            actor_email=accepting_user.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={"role": invitation.role, "membership_id": membership.id},
        )
        session.commit()
        session.refresh(membership)
        return membership
