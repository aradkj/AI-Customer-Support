"""Pydantic schemas for organization, membership, invitation, and policy endpoints."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.types import DataCategory, DataTransferPolicy, OrgRole


class DataTransferPolicySettings(BaseModel):
    """Structured data-transfer restriction settings stored on an organization."""

    restricted_data_categories: list[DataCategory] = Field(default_factory=list)
    allow_redacted_cloud_fallback: bool = False


class CreateOrganizationRequest(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    slug: str = Field(min_length=2, max_length=120, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    data_transfer_policy: DataTransferPolicy = DataTransferPolicy.LOCAL_ONLY
    restricted_data_categories: list[DataCategory] = Field(default_factory=list)
    allow_redacted_cloud_fallback: bool = False


class UpdateOrganizationRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    settings: dict[str, Any] | None = None


class UpdateDataTransferPolicyRequest(BaseModel):
    data_transfer_policy: DataTransferPolicy
    restricted_data_categories: list[DataCategory] = Field(default_factory=list)
    allow_redacted_cloud_fallback: bool = False


class OrganizationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    slug: str
    status: str
    data_transfer_policy: str
    settings: dict[str, Any]
    deactivated_at: datetime | None
    created_at: datetime
    updated_at: datetime


class OrganizationListResponse(BaseModel):
    items: list[OrganizationResponse]
    total: int
    limit: int
    offset: int


class MembershipResponse(BaseModel):
    id: str
    organization_id: str
    user_id: str
    email: str
    full_name: str
    role: str
    status: str
    invited_at: datetime | None
    accepted_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MembershipListResponse(BaseModel):
    items: list[MembershipResponse]
    total: int
    limit: int
    offset: int


class UpdateMembershipRoleRequest(BaseModel):
    role: OrgRole


class TransferOwnershipRequest(BaseModel):
    new_owner_user_id: str = Field(min_length=1, max_length=36)


class CreateInvitationRequest(BaseModel):
    email: EmailStr
    role: OrgRole

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class InvitationResponse(BaseModel):
    id: str
    organization_id: str
    email: str
    role: str
    status: str
    invited_by_user_id: str | None
    accepted_by_user_id: str | None
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class InvitationCreatedResponse(BaseModel):
    invitation: InvitationResponse
    invitation_token: str
    email_sent: bool
    delivery_note: str


class InvitationListResponse(BaseModel):
    items: list[InvitationResponse]
    total: int
    limit: int
    offset: int


class AcceptInvitationRequest(BaseModel):
    token: str = Field(min_length=20, max_length=512)


class DataTransferEvaluationRequest(BaseModel):
    data_categories: list[DataCategory] = Field(default_factory=list)


class DataTransferEvaluationResponse(BaseModel):
    allow_cloud: bool
    requires_redaction: bool
    policy: str | None
    reason: str
    blocked_categories: list[str]
