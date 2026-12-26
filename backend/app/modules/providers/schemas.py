"""Pydantic schemas for provider admin, org AI config, routing, usage, and reindex APIs."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.core.types import AICapability, DataClassification


class ProviderStatusResponse(BaseModel):
    provider_id: str
    display_name: str
    locality: str
    configured: bool
    enabled: bool
    capabilities: list[str]
    health_state: str
    last_latency_ms: float | None
    last_error_kind: str | None
    detail: str


class ModelDescriptorResponse(BaseModel):
    provider_id: str
    model_id: str
    display_name: str
    locality: str
    capabilities: list[str]
    available: bool
    discovered: bool
    family: str | None
    context_window: int | None
    embedding_dimensions: int | None
    input_cost_per_1k_tokens: float | None
    output_cost_per_1k_tokens: float | None


class OrgAIConfigResponse(BaseModel):
    organization_id: str
    preferred_chat_provider: str
    preferred_chat_model: str
    preferred_embedding_provider: str
    preferred_embedding_model: str
    preferred_embedding_dimensions: int
    allowed_providers: list[str]
    allowed_models: list[str]
    prefer_local: bool
    fallback_enabled: bool
    max_latency_ms: int | None
    daily_token_limit: int | None


class UpdateOrgAIConfigRequest(BaseModel):
    preferred_chat_provider: str = Field(min_length=1, max_length=64)
    preferred_chat_model: str = Field(min_length=1, max_length=120)
    preferred_embedding_provider: str = Field(min_length=1, max_length=64)
    preferred_embedding_model: str = Field(min_length=1, max_length=120)
    preferred_embedding_dimensions: int = Field(default=768, ge=1, le=4096)
    allowed_providers: list[str] = Field(min_length=1)
    allowed_models: list[str] = Field(default_factory=list)
    prefer_local: bool = True
    fallback_enabled: bool = False
    max_latency_ms: int | None = Field(default=None, ge=100, le=300000)
    daily_token_limit: int | None = Field(default=None, ge=1000)


class RoutePreviewRequest(BaseModel):
    capability: AICapability = AICapability.CHAT
    classification: DataClassification | None = None


class RouteCandidateResponse(BaseModel):
    provider_id: str
    model_id: str
    locality: str


class RejectedCandidateResponse(BaseModel):
    provider_id: str
    model_id: str
    reason: str


class RoutePreviewResponse(BaseModel):
    decision_id: str
    capability: str
    selected: RouteCandidateResponse | None
    fallback_chain: list[RouteCandidateResponse]
    cloud_permitted: bool
    policy_name: str | None
    policy_reason: str
    classification: str | None
    rejected_candidates: list[RejectedCandidateResponse]


class AIUsageEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    provider_id: str
    model_id: str
    capability: str
    locality: str
    request_id: str
    routing_decision_id: str
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    embedding_input_count: int | None
    latency_ms: float
    retry_count: int
    fallback_count: int
    success: bool
    error_kind: str | None
    estimated_cost_usd: float | None
    created_at: datetime


class AIUsageListResponse(BaseModel):
    items: list[AIUsageEventResponse]
    total: int
    total_tokens_known: int
    estimated_cost_usd_known: float
    limit: int
    offset: int


class ReindexRequest(BaseModel):
    target_provider: str = Field(min_length=1, max_length=64)
    target_model: str = Field(min_length=1, max_length=120)
    target_dimensions: int = Field(ge=1, le=4096)
    classification: DataClassification | None = DataClassification.INTERNAL


class ReindexJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    target_provider: str
    target_model: str
    target_dimensions: int
    status: str
    total_chunks: int
    processed_chunks: int
    failed_chunks: int
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
