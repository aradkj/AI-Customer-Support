"""Centralized RBAC permission model and role hierarchy."""

from enum import StrEnum

from app.core.types import OrgRole


class Permission(StrEnum):
    """Explicit permissions evaluated at API and service boundaries."""

    ORG_READ = "org:read"
    ORG_UPDATE = "org:update"
    ORG_DEACTIVATE = "org:deactivate"
    ORG_REACTIVATE = "org:reactivate"
    POLICY_READ = "policy:read"
    POLICY_UPDATE = "policy:update"
    MEMBER_READ = "member:read"
    MEMBER_UPDATE_ROLE = "member:update_role"
    MEMBER_SUSPEND = "member:suspend"
    MEMBER_REVOKE = "member:revoke"
    OWNERSHIP_TRANSFER = "org:transfer_ownership"
    INVITATION_READ = "invitation:read"
    INVITATION_CREATE = "invitation:create"
    INVITATION_REVOKE = "invitation:revoke"
    AUDIT_READ = "audit:read"
    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_MANAGE = "knowledge:manage"
    DOCUMENT_READ = "document:read"
    DOCUMENT_UPLOAD = "document:upload"
    DOCUMENT_MANAGE = "document:manage"
    DOCUMENT_DELETE = "document:delete"
    RETRIEVAL_QUERY = "retrieval:query"
    AI_CONFIG_READ = "ai_config:read"
    AI_CONFIG_UPDATE = "ai_config:update"
    AI_USAGE_READ = "ai_usage:read"
    AI_REINDEX = "ai:reindex"
    TICKET_CUSTOMER_READ = "ticket:customer_read"
    TICKET_CUSTOMER_WRITE = "ticket:customer_write"
    TICKET_READ = "ticket:read"
    TICKET_MANAGE = "ticket:manage"
    TICKET_ASSIGN = "ticket:assign"
    TICKET_ESCALATE = "ticket:escalate"
    ANALYTICS_READ = "analytics:read"
    INTEGRATION_READ = "integration:read"
    INTEGRATION_MANAGE = "integration:manage"


ROLE_RANK: dict[OrgRole, int] = {
    OrgRole.VIEWER: 10,
    OrgRole.SUPPORT_AGENT: 20,
    OrgRole.SUPERVISOR: 30,
    OrgRole.ORG_ADMIN: 40,
    OrgRole.OWNER: 50,
}

ROLE_PERMISSIONS: dict[OrgRole, frozenset[Permission]] = {
    OrgRole.VIEWER: frozenset(
        {
            Permission.ORG_READ,
            Permission.POLICY_READ,
            Permission.MEMBER_READ,
            Permission.KNOWLEDGE_READ,
            Permission.DOCUMENT_READ,
            Permission.RETRIEVAL_QUERY,
            Permission.TICKET_CUSTOMER_READ,
            Permission.TICKET_CUSTOMER_WRITE,
        }
    ),
    OrgRole.SUPPORT_AGENT: frozenset(
        {
            Permission.ORG_READ,
            Permission.POLICY_READ,
            Permission.MEMBER_READ,
            Permission.KNOWLEDGE_READ,
            Permission.DOCUMENT_READ,
            Permission.RETRIEVAL_QUERY,
            Permission.TICKET_CUSTOMER_READ,
            Permission.TICKET_CUSTOMER_WRITE,
            Permission.TICKET_READ,
            Permission.TICKET_MANAGE,
            Permission.TICKET_ESCALATE,
        }
    ),
    OrgRole.SUPERVISOR: frozenset(
        {
            Permission.ORG_READ,
            Permission.POLICY_READ,
            Permission.MEMBER_READ,
            Permission.INVITATION_READ,
            Permission.AUDIT_READ,
            Permission.KNOWLEDGE_READ,
            Permission.DOCUMENT_READ,
            Permission.DOCUMENT_UPLOAD,
            Permission.RETRIEVAL_QUERY,
            Permission.AI_CONFIG_READ,
            Permission.AI_USAGE_READ,
            Permission.TICKET_CUSTOMER_READ,
            Permission.TICKET_CUSTOMER_WRITE,
            Permission.TICKET_READ,
            Permission.TICKET_MANAGE,
            Permission.TICKET_ASSIGN,
            Permission.TICKET_ESCALATE,
            Permission.ANALYTICS_READ,
            Permission.INTEGRATION_READ,
        }
    ),
    OrgRole.ORG_ADMIN: frozenset(
        {
            Permission.ORG_READ,
            Permission.ORG_UPDATE,
            Permission.POLICY_READ,
            Permission.POLICY_UPDATE,
            Permission.MEMBER_READ,
            Permission.MEMBER_UPDATE_ROLE,
            Permission.MEMBER_SUSPEND,
            Permission.MEMBER_REVOKE,
            Permission.INVITATION_READ,
            Permission.INVITATION_CREATE,
            Permission.INVITATION_REVOKE,
            Permission.AUDIT_READ,
            Permission.KNOWLEDGE_READ,
            Permission.KNOWLEDGE_MANAGE,
            Permission.DOCUMENT_READ,
            Permission.DOCUMENT_UPLOAD,
            Permission.DOCUMENT_MANAGE,
            Permission.DOCUMENT_DELETE,
            Permission.RETRIEVAL_QUERY,
            Permission.AI_CONFIG_READ,
            Permission.AI_CONFIG_UPDATE,
            Permission.AI_USAGE_READ,
            Permission.AI_REINDEX,
            Permission.TICKET_CUSTOMER_READ,
            Permission.TICKET_CUSTOMER_WRITE,
            Permission.TICKET_READ,
            Permission.TICKET_MANAGE,
            Permission.TICKET_ASSIGN,
            Permission.TICKET_ESCALATE,
            Permission.ANALYTICS_READ,
            Permission.INTEGRATION_READ,
            Permission.INTEGRATION_MANAGE,
        }
    ),
    OrgRole.OWNER: frozenset(
        {
            Permission.ORG_READ,
            Permission.ORG_UPDATE,
            Permission.ORG_DEACTIVATE,
            Permission.ORG_REACTIVATE,
            Permission.POLICY_READ,
            Permission.POLICY_UPDATE,
            Permission.MEMBER_READ,
            Permission.MEMBER_UPDATE_ROLE,
            Permission.MEMBER_SUSPEND,
            Permission.MEMBER_REVOKE,
            Permission.OWNERSHIP_TRANSFER,
            Permission.INVITATION_READ,
            Permission.INVITATION_CREATE,
            Permission.INVITATION_REVOKE,
            Permission.AUDIT_READ,
            Permission.KNOWLEDGE_READ,
            Permission.KNOWLEDGE_MANAGE,
            Permission.DOCUMENT_READ,
            Permission.DOCUMENT_UPLOAD,
            Permission.DOCUMENT_MANAGE,
            Permission.DOCUMENT_DELETE,
            Permission.RETRIEVAL_QUERY,
            Permission.AI_CONFIG_READ,
            Permission.AI_CONFIG_UPDATE,
            Permission.AI_USAGE_READ,
            Permission.AI_REINDEX,
            Permission.TICKET_CUSTOMER_READ,
            Permission.TICKET_CUSTOMER_WRITE,
            Permission.TICKET_READ,
            Permission.TICKET_MANAGE,
            Permission.TICKET_ASSIGN,
            Permission.TICKET_ESCALATE,
            Permission.ANALYTICS_READ,
            Permission.INTEGRATION_READ,
            Permission.INTEGRATION_MANAGE,
        }
    ),
}


def has_permission(role: OrgRole, permission: Permission) -> bool:
    """Return True if the given organization role grants ``permission``."""
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


def can_manage_role(actor_role: OrgRole, target_current_role: OrgRole) -> bool:
    """Prevent modifying peers at or above the actor's rank (except owner managing non-owner)."""
    if actor_role == OrgRole.OWNER:
        return True
    return ROLE_RANK[actor_role] > ROLE_RANK[target_current_role]


def can_assign_role(actor_role: OrgRole, new_role: OrgRole) -> bool:
    """Prevent privilege escalation: only owners may assign owner; admins only below admin."""
    if new_role == OrgRole.OWNER:
        return False  # Ownership changes must go through transfer_ownership.
    if actor_role == OrgRole.OWNER:
        return True
    if actor_role == OrgRole.ORG_ADMIN:
        return ROLE_RANK[new_role] < ROLE_RANK[OrgRole.OWNER]
    return False
