"""Unit tests for RBAC permission definitions and role hierarchy."""

import pytest

from app.core.types import OrgRole
from app.modules.organizations.permissions import (
    Permission,
    can_assign_role,
    can_manage_role,
    has_permission,
)


@pytest.mark.unit
def test_owner_has_all_org_permissions() -> None:
    for perm in Permission:
        assert has_permission(OrgRole.OWNER, perm), f"Owner missing {perm}"


@pytest.mark.unit
def test_viewer_is_read_only() -> None:
    assert has_permission(OrgRole.VIEWER, Permission.ORG_READ)
    assert has_permission(OrgRole.VIEWER, Permission.POLICY_READ)
    assert has_permission(OrgRole.VIEWER, Permission.MEMBER_READ)
    assert not has_permission(OrgRole.VIEWER, Permission.ORG_UPDATE)
    assert not has_permission(OrgRole.VIEWER, Permission.POLICY_UPDATE)
    assert not has_permission(OrgRole.VIEWER, Permission.INVITATION_CREATE)
    assert not has_permission(OrgRole.VIEWER, Permission.AUDIT_READ)


@pytest.mark.unit
def test_supervisor_can_read_audit_but_cannot_mutate_members() -> None:
    assert has_permission(OrgRole.SUPERVISOR, Permission.AUDIT_READ)
    assert has_permission(OrgRole.SUPERVISOR, Permission.INVITATION_READ)
    assert not has_permission(OrgRole.SUPERVISOR, Permission.MEMBER_UPDATE_ROLE)
    assert not has_permission(OrgRole.SUPERVISOR, Permission.INVITATION_CREATE)


@pytest.mark.unit
def test_org_admin_cannot_transfer_ownership_or_deactivate_org() -> None:
    assert has_permission(OrgRole.ORG_ADMIN, Permission.MEMBER_UPDATE_ROLE)
    assert has_permission(OrgRole.ORG_ADMIN, Permission.POLICY_UPDATE)
    assert not has_permission(OrgRole.ORG_ADMIN, Permission.OWNERSHIP_TRANSFER)
    assert not has_permission(OrgRole.ORG_ADMIN, Permission.ORG_DEACTIVATE)


@pytest.mark.unit
def test_privilege_escalation_guards() -> None:
    assert not can_assign_role(OrgRole.ORG_ADMIN, OrgRole.OWNER)
    assert not can_assign_role(OrgRole.OWNER, OrgRole.OWNER)
    assert can_assign_role(OrgRole.ORG_ADMIN, OrgRole.SUPERVISOR)
    assert not can_assign_role(OrgRole.SUPERVISOR, OrgRole.SUPPORT_AGENT)

    assert not can_manage_role(OrgRole.ORG_ADMIN, OrgRole.OWNER)
    assert not can_manage_role(OrgRole.ORG_ADMIN, OrgRole.ORG_ADMIN)
    assert can_manage_role(OrgRole.ORG_ADMIN, OrgRole.SUPERVISOR)
    assert can_manage_role(OrgRole.OWNER, OrgRole.ORG_ADMIN)
