"""Pydantic schemas for document management, versioning, and processing jobs."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DocumentVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    document_id: str
    version_number: int
    content_checksum: str
    file_size_bytes: int
    parsing_status: str
    indexing_status: str
    parser_name: str | None
    parser_version: str | None
    page_count: int | None
    block_count: int
    chunk_count: int
    error_message: str | None
    processed_at: datetime | None
    created_at: datetime


class ProcessingJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    document_id: str
    version_id: str
    status: str
    attempts: int
    max_attempts: int
    error_code: str | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DocumentResponse(BaseModel):
    id: str
    organization_id: str
    original_filename: str
    display_name: str
    mime_type: str
    file_extension: str
    file_size_bytes: int
    checksum: str
    status: str
    current_version_id: str | None
    current_version_number: int
    error_message: str | None
    metadata: dict[str, Any]
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DocumentUploadResponse(BaseModel):
    document: DocumentResponse
    version: DocumentVersionResponse
    job: ProcessingJobResponse


class DocumentListResponse(BaseModel):
    items: list[DocumentResponse]
    total: int
    limit: int
    offset: int


class UpdateDocumentMetadataRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    metadata: dict[str, Any] | None = None
