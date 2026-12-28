"""Pydantic schemas for ticketing, assignments, escalations, and customer/operator APIs."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.types import TicketPriority, TicketStatus


class CreateTicketRequest(BaseModel):
    subject: str = Field(min_length=2, max_length=200)
    description: str = Field(min_length=1, max_length=5000)
    priority: TicketPriority = TicketPriority.NORMAL
    category: str = Field(default="general", min_length=1, max_length=64)
    conversation_id: str | None = Field(default=None, max_length=36)


class AssignTicketRequest(BaseModel):
    assignee_user_id: str = Field(min_length=1, max_length=36)
    reason: str = Field(default="", max_length=500)
    expected_version: int | None = Field(default=None, ge=1)


class UnassignTicketRequest(BaseModel):
    reason: str = Field(default="", max_length=500)
    expected_version: int | None = Field(default=None, ge=1)


class TransitionStatusRequest(BaseModel):
    status: TicketStatus
    reason: str = Field(default="", max_length=500)
    expected_version: int | None = Field(default=None, ge=1)


class UpdatePriorityRequest(BaseModel):
    priority: TicketPriority
    reason: str = Field(default="", max_length=500)
    expected_version: int | None = Field(default=None, ge=1)


class UpdateCategoryRequest(BaseModel):
    category: str = Field(min_length=1, max_length=64)
    expected_version: int | None = Field(default=None, ge=1)


class EscalateTicketRequest(BaseModel):
    reason: str = Field(min_length=2, max_length=2000)
    new_priority: TicketPriority = TicketPriority.HIGH
    new_assignee_id: str | None = Field(default=None, max_length=36)
    idempotency_key: str | None = Field(default=None, max_length=120)
    expected_version: int | None = Field(default=None, ge=1)


class AddTicketMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=5000)


class TicketReasonRequest(BaseModel):
    reason: str = Field(default="", max_length=500)
    expected_version: int | None = Field(default=None, ge=1)


class TicketResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    ticket_number: str
    customer_user_id: str | None
    conversation_id: str | None
    agent_execution_id: str | None
    subject: str
    description: str
    status: str
    priority: str
    category: str
    source: str
    handoff_reason: str | None
    handoff_summary: str | None
    evidence_refs_json: list[dict[str, Any]]
    assigned_to_user_id: str | None
    version: int
    reopen_count: int
    first_assigned_at: datetime | None
    resolved_at: datetime | None
    closed_at: datetime | None
    reopened_at: datetime | None
    created_at: datetime
    updated_at: datetime


class TicketListResponse(BaseModel):
    items: list[TicketResponse]
    total: int
    limit: int
    offset: int


class TicketMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ticket_id: str
    author_user_id: str | None
    message_type: str
    content: str
    is_internal: bool
    conversation_message_id: str | None
    created_at: datetime


class TicketAssignmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ticket_id: str
    previous_assignee_id: str | None
    new_assignee_id: str | None
    assigned_by_user_id: str | None
    reason: str
    created_at: datetime


class TicketEscalationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ticket_id: str
    escalated_by_user_id: str | None
    previous_priority: str
    new_priority: str
    previous_assignee_id: str | None
    new_assignee_id: str | None
    reason: str
    created_at: datetime


class TicketHistoryResponse(BaseModel):
    ticket: TicketResponse
    messages: list[TicketMessageResponse]
    assignments: list[TicketAssignmentResponse]
    escalations: list[TicketEscalationResponse]
