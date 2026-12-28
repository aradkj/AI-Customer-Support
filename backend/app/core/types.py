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


class SupportIntent(StrEnum):
    """Industry-independent customer support intent categories."""

    GENERAL_QUESTION = "general_question"
    PRODUCT_INFO = "product_info"
    PRICING_AVAILABILITY = "pricing_availability"
    TECHNICAL_SUPPORT = "technical_support"
    TROUBLESHOOTING = "troubleshooting"
    ACCOUNT_BILLING = "account_billing"
    ORDER_STATUS = "order_status"
    COMPLAINT = "complaint"
    REFUND_CANCELLATION = "refund_cancellation"
    POLICY_INQUIRY = "policy_inquiry"
    DOCUMENTATION_REQUEST = "documentation_request"
    HUMAN_AGENT_REQUEST = "human_agent_request"
    UNKNOWN = "unknown"


class RiskDecision(StrEnum):
    """Conservative risk-assessment decision for incoming support requests."""

    NORMAL = "normal"
    RESTRICTED = "restricted"
    CLARIFICATION_REQUIRED = "clarification_required"
    HUMAN_REVIEW_REQUIRED = "human_review_required"
    REFUSE_OR_ABSTAIN = "refuse_or_abstain"


class EvidenceOutcome(StrEnum):
    """Evidence verification outcome controlling answer vs abstention vs handoff."""

    SUFFICIENT = "sufficient"
    INSUFFICIENT = "insufficient"
    CONTRADICTORY = "contradictory"
    OUTDATED = "outdated"
    VERIFICATION_FAILED = "verification_failed"


class AgentOutcome(StrEnum):
    """Final typed outcome emitted by the single-agent LangGraph workflow."""

    ANSWERED = "answered"
    CLARIFICATION = "clarification"
    ABSTAINED = "abstained"
    HANDOFF_RECOMMENDED = "handoff_recommended"
    REFUSED = "refused"
    FAILED = "failed"


class ConversationStatus(StrEnum):
    """Lifecycle status for a customer support conversation."""

    OPEN = "open"
    HANDOFF_REQUESTED = "handoff_requested"
    CLOSED = "closed"


class MessageRole(StrEnum):
    """Role of a message within a conversation."""

    CUSTOMER = "customer"
    ASSISTANT = "assistant"
    INTERNAL_NOTE = "internal_note"
    SYSTEM = "system"


class TicketStatus(StrEnum):
    """Explicit lifecycle statuses for a support ticket."""

    OPEN = "open"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    WAITING_FOR_CUSTOMER = "waiting_for_customer"
    WAITING_FOR_INTERNAL_REVIEW = "waiting_for_internal_review"
    RESOLVED = "resolved"
    CLOSED = "closed"


class TicketPriority(StrEnum):
    """Support ticket priority levels."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class TicketSource(StrEnum):
    """Origin channel of a support ticket."""

    CUSTOMER = "customer"
    AI_HANDOFF = "ai_handoff"
    OPERATOR = "operator"
    API = "api"


class HandoffReason(StrEnum):
    """Typed reason codes for AI-to-human handoff escalation."""

    CUSTOMER_REQUESTED_HUMAN = "customer_requested_human"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    CONTRADICTORY_EVIDENCE = "contradictory_evidence"
    OUTDATED_EVIDENCE = "outdated_evidence"
    PROMPT_INJECTION_CONCERN = "prompt_injection_concern"
    HIGH_RISK_REQUEST = "high_risk_request"
    RESPONSE_VERIFICATION_FAILURE = "response_verification_failure"
    PROVIDER_FAILURE = "provider_failure"
    UNSAFE_REQUEST = "unsafe_request"
    OTHER = "other"


class TicketMessageType(StrEnum):
    """Visibility-enforced message types within a ticket."""

    CUSTOMER_REPLY = "customer_reply"
    OPERATOR_REPLY = "operator_reply"
    INTERNAL_NOTE = "internal_note"
    SYSTEM_EVENT = "system_event"
