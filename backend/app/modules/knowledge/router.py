"""Organization-scoped knowledge collections, hybrid retrieval, and citation endpoints."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import ConflictError, NotFoundError
from app.core.types import AuditOutcome, CollectionStatus
from app.modules.audit.service import AuditService
from app.modules.documents.models import Document
from app.modules.documents.schemas import DocumentResponse
from app.modules.knowledge.citations import CitationService
from app.modules.knowledge.models import CollectionDocument, KnowledgeCollection
from app.modules.knowledge.retrieval import HybridRetrievalService
from app.modules.knowledge.schemas import (
    AssociateDocumentRequest,
    CitationResponse,
    CollectionListResponse,
    CollectionResponse,
    ConflictDiagnosticResponse,
    CreateCollectionRequest,
    EvidenceDiagnosticsResponse,
    ResolvedCitationResponse,
    RetrievalHitResponse,
    RetrievalQueryRequest,
    RetrievalQueryResponse,
    UpdateCollectionRequest,
)
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission

router = APIRouter(prefix="/organizations/{org_id}", tags=["knowledge"])
_audit = AuditService()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _to_collection_response(col: KnowledgeCollection) -> CollectionResponse:
    return CollectionResponse(
        id=col.id,
        organization_id=col.organization_id,
        name=col.name,
        description=col.description,
        status=col.status,
        metadata=col.metadata_json or {},
        archived_at=col.archived_at,
        created_at=col.created_at,
        updated_at=col.updated_at,
    )


@router.post(
    "/collections",
    response_model=CollectionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a knowledge collection",
)
def create_collection(
    payload: CreateCollectionRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.KNOWLEDGE_MANAGE)),
    db: Session = Depends(get_db),
) -> CollectionResponse:
    existing = db.execute(
        select(KnowledgeCollection).where(
            KnowledgeCollection.organization_id == ctx.organization.id,
            KnowledgeCollection.name == payload.name.strip(),
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError("A collection with this name already exists.", code="collection_exists")

    col = KnowledgeCollection(
        organization_id=ctx.organization.id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        status=CollectionStatus.ACTIVE.value,
        metadata_json=payload.metadata,
        created_by_user_id=ctx.user.id,
    )
    db.add(col)
    db.flush()
    _audit.record(
        db,
        action="collection.created",
        target_type="knowledge_collection",
        target_id=col.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
        metadata={"name": col.name},
    )
    db.flush()
    db.commit()
    return _to_collection_response(col)


@router.get(
    "/collections",
    response_model=CollectionListResponse,
    summary="List organization knowledge collections",
)
def list_collections(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.KNOWLEDGE_READ)),
    db: Session = Depends(get_db),
) -> CollectionListResponse:
    filters = [KnowledgeCollection.organization_id == ctx.organization.id]
    total = int(db.execute(select(func.count(KnowledgeCollection.id)).where(*filters)).scalar_one())
    items = (
        db.execute(
            select(KnowledgeCollection)
            .where(*filters)
            .order_by(KnowledgeCollection.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return CollectionListResponse(
        items=[_to_collection_response(c) for c in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/collections/{collection_id}",
    response_model=CollectionResponse,
    summary="Get knowledge collection details",
)
def get_collection(
    collection_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.KNOWLEDGE_READ)),
    db: Session = Depends(get_db),
) -> CollectionResponse:
    col = db.execute(
        select(KnowledgeCollection).where(
            KnowledgeCollection.id == collection_id,
            KnowledgeCollection.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if col is None:
        raise NotFoundError("Collection not found.", code="collection_not_found")
    return _to_collection_response(col)


@router.patch(
    "/collections/{collection_id}",
    response_model=CollectionResponse,
    summary="Update a knowledge collection",
)
def update_collection(
    collection_id: str,
    payload: UpdateCollectionRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.KNOWLEDGE_MANAGE)),
    db: Session = Depends(get_db),
) -> CollectionResponse:
    col = db.execute(
        select(KnowledgeCollection).where(
            KnowledgeCollection.id == collection_id,
            KnowledgeCollection.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if col is None:
        raise NotFoundError("Collection not found.", code="collection_not_found")
    if payload.name is not None:
        col.name = payload.name.strip()
    if payload.description is not None:
        col.description = payload.description.strip()
    if payload.metadata is not None:
        merged = dict(col.metadata_json or {})
        merged.update(payload.metadata)
        col.metadata_json = merged
    _audit.record(
        db,
        action="collection.updated",
        target_type="knowledge_collection",
        target_id=col.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
    )
    db.flush()
    db.commit()
    return _to_collection_response(col)


@router.post(
    "/collections/{collection_id}/archive",
    response_model=CollectionResponse,
    summary="Archive a knowledge collection",
)
def archive_collection(
    collection_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.KNOWLEDGE_MANAGE)),
    db: Session = Depends(get_db),
) -> CollectionResponse:
    col = db.execute(
        select(KnowledgeCollection).where(
            KnowledgeCollection.id == collection_id,
            KnowledgeCollection.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if col is None:
        raise NotFoundError("Collection not found.", code="collection_not_found")
    col.status = CollectionStatus.ARCHIVED.value
    col.archived_at = _utc_now()
    _audit.record(
        db,
        action="collection.archived",
        target_type="knowledge_collection",
        target_id=col.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
    )
    db.flush()
    db.commit()
    return _to_collection_response(col)


@router.post(
    "/collections/{collection_id}/documents",
    status_code=status.HTTP_201_CREATED,
    summary="Associate a document with a collection",
)
def add_document_to_collection(
    collection_id: str,
    payload: AssociateDocumentRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.KNOWLEDGE_MANAGE)),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    col = db.execute(
        select(KnowledgeCollection).where(
            KnowledgeCollection.id == collection_id,
            KnowledgeCollection.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if col is None:
        raise NotFoundError("Collection not found.", code="collection_not_found")

    doc = db.execute(
        select(Document).where(
            Document.id == payload.document_id,
            Document.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.", code="document_not_found")

    existing = db.execute(
        select(CollectionDocument).where(
            CollectionDocument.collection_id == col.id,
            CollectionDocument.document_id == doc.id,
            CollectionDocument.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            CollectionDocument(
                organization_id=ctx.organization.id,
                collection_id=col.id,
                document_id=doc.id,
            )
        )
        db.flush()
        db.commit()
    return {"collection_id": col.id, "document_id": doc.id}


@router.delete(
    "/collections/{collection_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a document association from a collection",
)
def remove_document_from_collection(
    collection_id: str,
    document_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.KNOWLEDGE_MANAGE)),
    db: Session = Depends(get_db),
) -> Response:
    link = db.execute(
        select(CollectionDocument).where(
            CollectionDocument.collection_id == collection_id,
            CollectionDocument.document_id == document_id,
            CollectionDocument.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if link is None:
        raise NotFoundError("Document association not found.", code="association_not_found")
    db.delete(link)
    db.flush()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/collections/{collection_id}/documents",
    response_model=list[DocumentResponse],
    summary="List documents in a knowledge collection",
)
def list_collection_documents(
    collection_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.KNOWLEDGE_READ)),
    db: Session = Depends(get_db),
) -> list[DocumentResponse]:
    col = db.execute(
        select(KnowledgeCollection).where(
            KnowledgeCollection.id == collection_id,
            KnowledgeCollection.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if col is None:
        raise NotFoundError("Collection not found.", code="collection_not_found")

    docs = (
        db.execute(
            select(Document)
            .join(CollectionDocument, CollectionDocument.document_id == Document.id)
            .where(
                CollectionDocument.collection_id == col.id,
                CollectionDocument.organization_id == ctx.organization.id,
                Document.organization_id == ctx.organization.id,
            )
            .order_by(Document.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [
        DocumentResponse(
            id=d.id,
            organization_id=d.organization_id,
            original_filename=d.original_filename,
            display_name=d.display_name,
            mime_type=d.mime_type,
            file_extension=d.file_extension,
            file_size_bytes=d.file_size_bytes,
            checksum=d.checksum,
            status=d.status,
            current_version_id=d.current_version_id,
            current_version_number=d.current_version_number,
            error_message=d.error_message,
            metadata=d.metadata_json or {},
            archived_at=d.archived_at,
            created_at=d.created_at,
            updated_at=d.updated_at,
        )
        for d in docs
    ]


@router.post(
    "/retrieval/query",
    response_model=RetrievalQueryResponse,
    summary="Run hybrid lexical + semantic RAG retrieval with citations and diagnostics",
)
def query_retrieval(
    payload: RetrievalQueryRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.RETRIEVAL_QUERY)),
    db: Session = Depends(get_db),
) -> RetrievalQueryResponse:
    if payload.collection_id is not None:
        col = db.execute(
            select(KnowledgeCollection).where(
                KnowledgeCollection.id == payload.collection_id,
                KnowledgeCollection.organization_id == ctx.organization.id,
            )
        ).scalar_one_or_none()
        if col is None:
            raise NotFoundError("Collection not found.", code="collection_not_found")

    service = HybridRetrievalService(
        settings=request.app.state.settings,
        embedding_provider=request.app.state.embedding_provider,
    )
    result = service.retrieve(
        db,
        organization_id=ctx.organization.id,
        query=payload.query,
        collection_id=payload.collection_id,
        top_k=payload.top_k,
        include_historical=payload.include_historical,
        metadata_filters=payload.metadata_filters,
    )
    return RetrievalQueryResponse(
        query=result.query,
        items=[
            RetrievalHitResponse(
                rank=h.rank,
                citation=CitationResponse(
                    citation_id=h.citation.citation_id,
                    organization_id=h.citation.organization_id,
                    document_id=h.citation.document_id,
                    version_id=h.citation.version_id,
                    version_number=h.citation.version_number,
                    chunk_id=h.citation.chunk_id,
                    display_name=h.citation.display_name,
                    original_filename=h.citation.original_filename,
                    page_number=h.citation.page_number,
                    heading_path=list(h.citation.heading_path),
                    content_checksum=h.citation.content_checksum,
                ),
                content=h.content,
                retrieval_source=h.retrieval_source.value,
                semantic_score=h.semantic_score,
                lexical_score=h.lexical_score,
                fusion_score=h.fusion_score,
                rerank_score=h.rerank_score,
                is_active_version=h.is_active_version,
            )
            for h in result.items
        ],
        diagnostics=EvidenceDiagnosticsResponse(
            candidate_count=result.diagnostics.candidate_count,
            relevant_count=result.diagnostics.relevant_count,
            best_score=result.diagnostics.best_score,
            source_diversity=result.diagnostics.source_diversity,
            duplicate_ratio=result.diagnostics.duplicate_ratio,
            has_outdated_versions=result.diagnostics.has_outdated_versions,
            is_sufficient=result.diagnostics.is_sufficient,
            insufficient_reason=result.diagnostics.insufficient_reason,
            conflicts=[
                ConflictDiagnosticResponse(
                    attribute=c.attribute,
                    values=list(c.values),
                    chunk_ids=list(c.chunk_ids),
                    explanation=c.explanation,
                )
                for c in result.diagnostics.conflicts
            ],
        ),
        embedding_provider=result.embedding_identity.provider
        if result.embedding_identity
        else None,
        embedding_model=result.embedding_identity.model if result.embedding_identity else None,
        embedding_dimensions=result.embedding_identity.dimensions
        if result.embedding_identity
        else None,
        reranker_name=result.reranker_name,
        semantic_candidate_count=result.semantic_candidate_count,
        lexical_candidate_count=result.lexical_candidate_count,
        latency_ms=result.latency_ms,
    )


@router.get(
    "/citations/{citation_id}",
    response_model=ResolvedCitationResponse,
    summary="Resolve and verify a citation strictly inside the organization",
)
def resolve_citation(
    citation_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_READ)),
    db: Session = Depends(get_db),
) -> ResolvedCitationResponse:
    resolved = CitationService().resolve(
        db,
        organization_id=ctx.organization.id,
        citation_id=citation_id,
    )
    ref = resolved.citation
    return ResolvedCitationResponse(
        citation=CitationResponse(
            citation_id=ref.citation_id,
            organization_id=ref.organization_id,
            document_id=ref.document_id,
            version_id=ref.version_id,
            version_number=ref.version_number,
            chunk_id=ref.chunk_id,
            display_name=ref.display_name,
            original_filename=ref.original_filename,
            page_number=ref.page_number,
            heading_path=list(ref.heading_path),
            content_checksum=ref.content_checksum,
        ),
        content=resolved.content,
        document_status=resolved.document_status,
        is_active_version=resolved.is_active_version,
    )
