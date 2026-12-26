"""Typed citation provenance and strict tenant-scoped citation resolution."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import NotFoundError
from app.modules.documents.models import Document, DocumentVersion
from app.modules.knowledge.models import DocumentChunk


@dataclass(frozen=True)
class CitationReference:
    """Stable citation pointer referencing an exact indexed document version and chunk."""

    citation_id: str
    organization_id: str
    document_id: str
    version_id: str
    version_number: int
    chunk_id: str
    display_name: str
    original_filename: str
    page_number: int | None
    heading_path: tuple[str, ...]
    content_checksum: str


@dataclass(frozen=True)
class ResolvedCitation:
    """Resolved citation backed by verified DB rows belonging to the caller's organization."""

    citation: CitationReference
    content: str
    document_status: str
    is_active_version: bool


def build_citation_id(*, version_id: str, chunk_id: str) -> str:
    return f"cit:{version_id}:{chunk_id}"


def parse_citation_id(citation_id: str) -> tuple[str, str]:
    parts = citation_id.split(":")
    if len(parts) != 3 or parts[0] != "cit" or not parts[1] or not parts[2]:
        raise NotFoundError("Invalid citation reference.", code="invalid_citation")
    return parts[1], parts[2]


class CitationService:
    """Resolves and validates citations strictly within an organization boundary."""

    def resolve(
        self,
        session: Session,
        *,
        organization_id: str,
        citation_id: str,
    ) -> ResolvedCitation:
        version_id, chunk_id = parse_citation_id(citation_id)
        row = session.execute(
            select(DocumentChunk, DocumentVersion, Document)
            .join(DocumentVersion, DocumentVersion.id == DocumentChunk.version_id)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.id == chunk_id,
                DocumentChunk.version_id == version_id,
                DocumentChunk.organization_id == organization_id,
                DocumentVersion.organization_id == organization_id,
                Document.organization_id == organization_id,
            )
        ).one_or_none()
        if row is None:
            raise NotFoundError("Citation source not found.", code="citation_not_found")

        chunk, version, doc = row
        ref = CitationReference(
            citation_id=build_citation_id(version_id=version.id, chunk_id=chunk.id),
            organization_id=doc.organization_id,
            document_id=doc.id,
            version_id=version.id,
            version_number=version.version_number,
            chunk_id=chunk.id,
            display_name=doc.display_name,
            original_filename=doc.original_filename,
            page_number=chunk.page_number,
            heading_path=tuple(chunk.heading_path_json or []),
            content_checksum=chunk.content_checksum,
        )
        return ResolvedCitation(
            citation=ref,
            content=chunk.content,
            document_status=doc.status,
            is_active_version=doc.current_version_id == version.id,
        )
