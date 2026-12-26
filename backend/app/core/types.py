"""Shared domain types and enumerations across modules."""

from enum import StrEnum
from typing import NewType

OrganizationId = NewType("OrganizationId", str)
UserId = NewType("UserId", str)
KnowledgeBaseId = NewType("KnowledgeBaseId", str)
DocumentId = NewType("DocumentId", str)
ConversationId = NewType("ConversationId", str)
TicketId = NewType("TicketId", str)


class UserRole(StrEnum):
    """Organization-scoped role-based access control roles."""

    SUPER_ADMIN = "super_admin"
    ORG_ADMIN = "org_admin"
    OPERATOR = "operator"
    VIEWER = "viewer"
    CUSTOMER = "customer"


class DataTransferPolicy(StrEnum):
    """Controls whether organization data may leave local inference boundaries."""

    LOCAL_ONLY = "local_only"
    CLOUD_ALLOWED_REDACTED = "cloud_allowed_redacted"
    CLOUD_ALLOWED = "cloud_allowed"
