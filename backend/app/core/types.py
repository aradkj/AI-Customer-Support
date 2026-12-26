"""Shared domain types and enumerations across modules."""

from enum import StrEnum
from typing import NewType

OrganizationId = NewType("OrganizationId", str)
UserId = NewType("UserId", str)
MembershipId = NewType("MembershipId", str)
InvitationId = NewType("InvitationId", str)
AuditEventId = NewType("AuditEventId", str)
KnowledgeBaseId = NewType("KnowledgeBaseId", str)
DocumentId = NewType("DocumentId", str)
ConversationId = NewType("ConversationId", str)
TicketId = NewType("TicketId", str)


class PlatformRole(StrEnum):
    """Platform-level role distinct from organization-scoped memberships."""

    PLATFORM_ADMIN = "platform_admin"
    USER = "user"


class OrgRole(StrEnum):
    """Organization-scoped role-based access control roles."""

    OWNER = "owner"
    ORG_ADMIN = "org_admin"
    SUPERVISOR = "supervisor"
    SUPPORT_AGENT = "support_agent"
    VIEWER = "viewer"


# Backward-compatible alias retained from Phase 0.
UserRole = OrgRole


class OrganizationStatus(StrEnum):
    """Lifecycle status for a tenant organization."""

    ACTIVE = "active"
    DEACTIVATED = "deactivated"


class UserStatus(StrEnum):
    """Lifecycle status for a platform user account."""

    ACTIVE = "active"
    INACTIVE = "inactive"
    SUSPENDED = "suspended"


class MembershipStatus(StrEnum):
    """Lifecycle status for a user's membership within an organization."""

    ACTIVE = "active"
    SUSPENDED = "suspended"
    REVOKED = "revoked"


class InvitationStatus(StrEnum):
    """Lifecycle status for an organization invitation."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    REVOKED = "revoked"
    EXPIRED = "expired"


class DataTransferPolicy(StrEnum):
    """Controls whether organization data may leave local inference boundaries."""

    LOCAL_ONLY = "LOCAL_ONLY"
    CLOUD_ALLOWED = "CLOUD_ALLOWED"
    HYBRID_WITH_DATA_RESTRICTIONS = "HYBRID_WITH_DATA_RESTRICTIONS"


class DataCategory(StrEnum):
    """Data sensitivity categories evaluated by hybrid data-transfer policies."""

    GENERAL = "general"
    PII = "pii"
    FINANCIAL = "financial"
    HEALTH = "health"
    CREDENTIALS = "credentials"
    LEGAL = "legal"


class AuditOutcome(StrEnum):
    """Outcome classification for audit events."""

    SUCCESS = "success"
    DENIED = "denied"
    FAILURE = "failure"
