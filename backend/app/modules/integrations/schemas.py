"""Pydantic schemas for organization-scoped integrations & webhook deliveries."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CreateIntegrationRequest(BaseModel):
    provider_type: Literal["webhook", "reference_echo"]
    name: str = Field(min_length=2, max_length=120)
    endpoint_url: str | None = Field(default=None, max_length=500)
    signing_secret: str | None = Field(default=None, min_length=32, max_length=256)
    subscribed_events: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)


class UpdateIntegrationRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    status: Literal["active", "disabled"] | None = None
    endpoint_url: str | None = Field(default=None, max_length=500)
    signing_secret: str | None = Field(default=None, min_length=32, max_length=256)
    subscribed_events: list[str] | None = None
    config: dict[str, Any] | None = None


class RotateSecretRequest(BaseModel):
    signing_secret: str | None = Field(default=None, min_length=32, max_length=256)


class IntegrationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    provider_type: str
    name: str
    status: str
    endpoint_url: str | None
    secret_hint: str | None
    subscribed_events_json: list[str]
    config_json: dict[str, Any]
    last_health_state: str
    last_error: str | None
    last_checked_at: datetime | None
    created_at: datetime
    updated_at: datetime


class WebhookDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    integration_id: str
    event_type: str
    idempotency_key: str
    payload_version: str
    status: str
    attempts: int
    max_attempts: int
    terminal_failure: bool
    http_status: int | None
    last_error: str | None
    lease_owner: str | None
    lease_expires_at: datetime | None
    last_attempt_at: datetime | None
    next_retry_at: datetime | None
    delivered_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DeliveryMetricsResponse(BaseModel):
    pending: int
    processing: int
    delivered: int
    failed: int
    skipped: int
    due_retries: int
    terminal_failures: int
    expired_leases: int


class TriggerTestEventRequest(BaseModel):
    event_type: str = Field(default="integration.test", min_length=2, max_length=80)
    idempotency_key: str | None = Field(default=None, max_length=120)


class InboundWebhookResult(BaseModel):
    accepted: bool
    nonce: str
    event_type: str
