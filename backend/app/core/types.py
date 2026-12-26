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


class CollectionStatus(StrEnum):
    """Lifecycle status for a knowledge collection."""

    ACTIVE = "active"
    ARCHIVED = "archived"


class DocumentStatus(StrEnum):
    """Lifecycle status for a logical document."""

    UPLOADED = "uploaded"
    PENDING_PROCESSING = "pending_processing"
    PROCESSING = "processing"
    INDEXED = "indexed"
    FAILED = "failed"
    ARCHIVED = "archived"


class VersionProcessingStatus(StrEnum):
    """Parsing/indexing status for an immutable document version."""

    PENDING = "pending"
    PROCESSING = "processing"
    INDEXED = "indexed"
    FAILED = "failed"


class JobStatus(StrEnum):
    """Lifecycle status for a document processing job."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class BlockType(StrEnum):
    """Structural block type preserved by document parsers."""

    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    CODE = "code"


class RetrievalSource(StrEnum):
    """Origin of a retrieval candidate."""

    SEMANTIC = "semantic"
    LEXICAL = "lexical"
    BOTH = "both"


class DataClassification(StrEnum):
    """Sensitivity classification evaluated by hybrid privacy-aware model routing."""

    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"


class ProviderLocality(StrEnum):
    """Whether an AI provider executes inside local trust boundaries or external cloud."""

    LOCAL = "local"
    CLOUD = "cloud"


class AICapability(StrEnum):
    """Explicit provider/model capabilities (never inferred from model names)."""

    CHAT = "chat"
    STREAMING_CHAT = "streaming_chat"
    EMBEDDING = "embedding"
    MODEL_DISCOVERY = "model_discovery"


class ProviderErrorKind(StrEnum):
    """Normalized failure classification across local and cloud AI providers."""

    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    AUTH_FAILURE = "auth_failure"
    INVALID_REQUEST = "invalid_request"
    MODEL_NOT_FOUND = "model_not_found"
    CAPABILITY_UNSUPPORTED = "capability_unsupported"
    CONTEXT_LENGTH_EXCEEDED = "context_length_exceeded"
    INVALID_RESPONSE = "invalid_response"
    POLICY_REJECTED = "policy_rejected"


class ProviderHealthState(StrEnum):
    """Cached operational health state of a provider."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


class ReindexStatus(StrEnum):
    """Lifecycle status for a controlled embedding reindex job."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
