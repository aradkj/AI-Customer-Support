"""Pydantic schemas for conversations and support-agent executions (no hidden CoT)."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CreateConversationRequest(BaseModel):
    subject: str = Field(default="", max_length=200)
    collection_id: str | None = Field(default=None, max_length=36)
    language: str = Field(default="en", min_length=2, max_length=16)


class SendMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    owner_user_id: str | None
    collection_id: str | None
    subject: str
    language: str
    status: str
    handoff_recommended: bool
    handoff_reason: str | None
    created_at: datetime
    updated_at: datetime


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    role: str
    content: str
    is_internal: bool
    language: str | None
    citations_json: list[dict[str, Any]]
    created_at: datetime


class AgentExecutionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    conversation_id: str
    customer_message_id: str | None
    assistant_message_id: str | None
    request_id: str
    outcome: str
    language: str
    intent: str
    intent_confidence: float
    risk_decision: str
    data_classification: str | None
    evidence_outcome: str
    prompt_injection_detected: bool
    handoff_recommended: bool
    handoff_reason: str | None
    abstention_reason: str | None
    provider_id: str | None
    model_id: str | None
    citations_json: list[dict[str, Any]]
    diagnostics_json: dict[str, Any]
    total_latency_ms: float
    step_count: int
    created_at: datetime


class SendMessageResponse(BaseModel):
    customer_message: MessageResponse
    assistant_message: MessageResponse
    execution: AgentExecutionResponse
    handoff_ticket_id: str | None = None
    handoff_ticket_number: str | None = None
    handoff_ticket_created: bool = False
    ticket_creation_status: str | None = None
