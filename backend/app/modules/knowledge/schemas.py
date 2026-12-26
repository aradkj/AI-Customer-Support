"""Pydantic schemas for knowledge collections, retrieval queries, and citations."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CreateCollectionRequest(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=2000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class UpdateCollectionRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    metadata: dict[str, Any] | None = None


class CollectionResponse(BaseModel):
    id: str
    organization_id: str
    name: str
    description: str
    status: str
    metadata: dict[str, Any]
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CollectionListResponse(BaseModel):
    items: list[CollectionResponse]
    total: int
    limit: int
    offset: int


class AssociateDocumentRequest(BaseModel):
    document_id: str = Field(min_length=1, max_length=36)


class CitationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    citation_id: str
    organization_id: str
    document_id: str
    version_id: str
    version_number: int
    chunk_id: str
    display_name: str
    original_filename: str
    page_number: int | None
    heading_path: list[str]
    content_checksum: str


class ResolvedCitationResponse(BaseModel):
    citation: CitationResponse
    content: str
    document_status: str
    is_active_version: bool


class ConflictDiagnosticResponse(BaseModel):
    attribute: str
    values: list[str]
    chunk_ids: list[str]
    explanation: str


class EvidenceDiagnosticsResponse(BaseModel):
    candidate_count: int
    relevant_count: int
    best_score: float
    source_diversity: int
    duplicate_ratio: float
    has_outdated_versions: bool
    is_sufficient: bool
    insufficient_reason: str | None
    conflicts: list[ConflictDiagnosticResponse]


class RetrievalQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    collection_id: str | None = Field(default=None, max_length=36)
    top_k: int = Field(default=5, ge=1, le=25)
    include_historical: bool = False
    metadata_filters: dict[str, str] | None = None


class RetrievalHitResponse(BaseModel):
    rank: int
    citation: CitationResponse
    content: str
    retrieval_source: str
    semantic_score: float | None
    lexical_score: float | None
    fusion_score: float
    rerank_score: float
    is_active_version: bool


class RetrievalQueryResponse(BaseModel):
    query: str
    items: list[RetrievalHitResponse]
    diagnostics: EvidenceDiagnosticsResponse
    embedding_provider: str | None
    embedding_model: str | None
    embedding_dimensions: int | None
    reranker_name: str
    semantic_candidate_count: int
    lexical_candidate_count: int
    latency_ms: float
