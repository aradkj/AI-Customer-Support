"""Organization-scoped document upload, versioning, lifecycle, and processing API."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import ConflictError, NotFoundError
from app.core.types import AuditOutcome, DocumentStatus, JobStatus, VersionProcessingStatus
from app.infrastructure.parsers import validate_upload
from app.modules.audit.service import AuditService
from app.modules.documents.models import Document, DocumentProcessingJob, DocumentVersion
from app.modules.documents.processing import DocumentProcessor
from app.modules.documents.schemas import (
    DocumentListResponse,
    DocumentResponse,
    DocumentUploadResponse,
    DocumentVersionResponse,
    ProcessingJobResponse,
    UpdateDocumentMetadataRequest,
)
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission

router = APIRouter(prefix="/organizations/{org_id}/documents", tags=["documents"])
_audit = AuditService()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _to_doc_response(doc: Document) -> DocumentResponse:
    return DocumentResponse(
        id=doc.id,
        organization_id=doc.organization_id,
        original_filename=doc.original_filename,
        display_name=doc.display_name,
        mime_type=doc.mime_type,
        file_extension=doc.file_extension,
        file_size_bytes=doc.file_size_bytes,
        checksum=doc.checksum,
        status=doc.status,
        current_version_id=doc.current_version_id,
        current_version_number=doc.current_version_number,
        error_message=doc.error_message,
        metadata=doc.metadata_json or {},
        archived_at=doc.archived_at,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def _get_processor(request: Request) -> DocumentProcessor:
    return DocumentProcessor(
        settings=request.app.state.settings,
        storage=request.app.state.storage,
        embedding_provider=request.app.state.embedding_provider,
    )


async def _read_bounded(file: UploadFile, max_bytes: int) -> bytes:
    """Read uploaded stream in chunks and abort immediately if over max_bytes."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            return b"X" * (max_bytes + 1)
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and process a new document",
)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    display_name: str | None = Query(default=None, max_length=200),
    process_now: bool = Query(default=True),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_UPLOAD)),
    db: Session = Depends(get_db),
) -> DocumentUploadResponse:
    settings = request.app.state.settings
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    raw = await _read_bounded(file, max_bytes)
    validated = validate_upload(
        filename=file.filename or "upload.bin",
        content_type=file.content_type,
        data=raw,
        max_size_bytes=max_bytes,
    )

    storage = request.app.state.storage
    storage_key, checksum = storage.put_bytes(
        organization_id=ctx.organization.id,
        extension=validated.extension,
        data=validated.data,
    )

    try:
        doc = Document(
            organization_id=ctx.organization.id,
            original_filename=validated.original_filename,
            display_name=(display_name or validated.display_name).strip()[:200],
            mime_type=validated.canonical_mime_type,
            file_extension=validated.extension,
            file_size_bytes=validated.size_bytes,
            checksum=checksum,
            storage_key=storage_key,
            status=DocumentStatus.PENDING_PROCESSING.value,
            created_by_user_id=ctx.user.id,
        )
        db.add(doc)
        db.flush()

        version = DocumentVersion(
            organization_id=ctx.organization.id,
            document_id=doc.id,
            version_number=1,
            content_checksum=checksum,
            storage_key=storage_key,
            file_size_bytes=validated.size_bytes,
            parsing_status=VersionProcessingStatus.PENDING.value,
            indexing_status=VersionProcessingStatus.PENDING.value,
            created_by_user_id=ctx.user.id,
        )
        db.add(version)
        db.flush()

        job = DocumentProcessingJob(
            organization_id=ctx.organization.id,
            document_id=doc.id,
            version_id=version.id,
            status=JobStatus.PENDING.value,
            max_attempts=settings.processing_max_attempts,
        )
        db.add(job)
        _audit.record(
            db,
            action="document.uploaded",
            target_type="document",
            target_id=doc.id,
            organization_id=ctx.organization.id,
            actor_user_id=ctx.user.id,
            actor_email=ctx.user.email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "version_id": version.id,
                "extension": validated.extension,
                "size_bytes": validated.size_bytes,
                "checksum": checksum,
            },
        )
        db.flush()
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(storage_key)
        raise

    if process_now:
        org_id = ctx.organization.id
        doc_id = doc.id
        version_id = version.id
        job = _get_processor(request).process_job(db, job=job)
        # Re-read updated doc/version inside an org-scoped RLS context.
        from app.core.tenant import apply_db_tenant_context

        apply_db_tenant_context(db, org_id=org_id, bypass_rls=False)
        doc = db.get(Document, doc_id) or doc
        version = db.get(DocumentVersion, version_id) or version

    return DocumentUploadResponse(
        document=_to_doc_response(doc),
        version=DocumentVersionResponse.model_validate(version, from_attributes=True),
        job=ProcessingJobResponse.model_validate(job, from_attributes=True),
    )


@router.get("", response_model=DocumentListResponse, summary="List organization documents")
def list_documents(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_READ)),
    db: Session = Depends(get_db),
) -> DocumentListResponse:
    filters = [Document.organization_id == ctx.organization.id]
    if status_filter:
        filters.append(Document.status == status_filter)
    total = int(db.execute(select(func.count(Document.id)).where(*filters)).scalar_one())
    items = (
        db.execute(
            select(Document)
            .where(*filters)
            .order_by(Document.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return DocumentListResponse(
        items=[_to_doc_response(d) for d in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{document_id}", response_model=DocumentResponse, summary="Get document metadata")
def get_document(
    document_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_READ)),
    db: Session = Depends(get_db),
) -> DocumentResponse:
    doc = db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.", code="document_not_found")
    return _to_doc_response(doc)


@router.patch(
    "/{document_id}",
    response_model=DocumentResponse,
    summary="Update document display metadata",
)
def update_document(
    document_id: str,
    payload: UpdateDocumentMetadataRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_MANAGE)),
    db: Session = Depends(get_db),
) -> DocumentResponse:
    doc = db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.", code="document_not_found")
    if payload.display_name is not None:
        doc.display_name = payload.display_name.strip()
    if payload.metadata is not None:
        merged = dict(doc.metadata_json or {})
        merged.update(payload.metadata)
        doc.metadata_json = merged
    _audit.record(
        db,
        action="document.updated",
        target_type="document",
        target_id=doc.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
    )
    db.flush()
    db.commit()
    return _to_doc_response(doc)


@router.post(
    "/{document_id}/versions",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a new immutable version of an existing document",
)
async def upload_new_version(
    document_id: str,
    request: Request,
    file: UploadFile = File(...),
    process_now: bool = Query(default=True),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_UPLOAD)),
    db: Session = Depends(get_db),
) -> DocumentUploadResponse:
    doc = db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.", code="document_not_found")

    settings = request.app.state.settings
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    raw = await _read_bounded(file, max_bytes)
    validated = validate_upload(
        filename=file.filename or doc.original_filename,
        content_type=file.content_type,
        data=raw,
        max_size_bytes=max_bytes,
    )

    storage = request.app.state.storage
    storage_key, checksum = storage.put_bytes(
        organization_id=ctx.organization.id,
        extension=validated.extension,
        data=validated.data,
    )

    max_ver = int(
        db.execute(
            select(func.coalesce(func.max(DocumentVersion.version_number), 0)).where(
                DocumentVersion.document_id == doc.id,
                DocumentVersion.organization_id == ctx.organization.id,
            )
        ).scalar_one()
    )
    version = DocumentVersion(
        organization_id=ctx.organization.id,
        document_id=doc.id,
        version_number=max_ver + 1,
        content_checksum=checksum,
        storage_key=storage_key,
        file_size_bytes=validated.size_bytes,
        parsing_status=VersionProcessingStatus.PENDING.value,
        indexing_status=VersionProcessingStatus.PENDING.value,
        created_by_user_id=ctx.user.id,
    )
    db.add(version)
    db.flush()

    job = DocumentProcessingJob(
        organization_id=ctx.organization.id,
        document_id=doc.id,
        version_id=version.id,
        status=JobStatus.PENDING.value,
        max_attempts=settings.processing_max_attempts,
    )
    db.add(job)
    _audit.record(
        db,
        action="document.version_created",
        target_type="document_version",
        target_id=version.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
        metadata={"document_id": doc.id, "version_number": version.version_number},
    )
    db.flush()
    db.commit()

    if process_now:
        org_id = ctx.organization.id
        doc_id = doc.id
        version_id = version.id
        job = _get_processor(request).process_job(db, job=job)
        # Re-read updated doc/version inside an org-scoped RLS context.
        from app.core.tenant import apply_db_tenant_context

        apply_db_tenant_context(db, org_id=org_id, bypass_rls=False)
        doc = db.get(Document, doc_id) or doc
        version = db.get(DocumentVersion, version_id) or version

    return DocumentUploadResponse(
        document=_to_doc_response(doc),
        version=DocumentVersionResponse.model_validate(version, from_attributes=True),
        job=ProcessingJobResponse.model_validate(job, from_attributes=True),
    )


@router.get(
    "/{document_id}/versions",
    response_model=list[DocumentVersionResponse],
    summary="List all versions for a document",
)
def list_versions(
    document_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_READ)),
    db: Session = Depends(get_db),
) -> list[DocumentVersionResponse]:
    versions = (
        db.execute(
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.organization_id == ctx.organization.id,
            )
            .order_by(DocumentVersion.version_number.desc())
        )
        .scalars()
        .all()
    )
    return [DocumentVersionResponse.model_validate(v, from_attributes=True) for v in versions]


@router.get(
    "/{document_id}/jobs",
    response_model=list[ProcessingJobResponse],
    summary="List processing jobs for a document",
)
def list_jobs(
    document_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_READ)),
    db: Session = Depends(get_db),
) -> list[ProcessingJobResponse]:
    jobs = (
        db.execute(
            select(DocumentProcessingJob)
            .where(
                DocumentProcessingJob.document_id == document_id,
                DocumentProcessingJob.organization_id == ctx.organization.id,
            )
            .order_by(DocumentProcessingJob.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [ProcessingJobResponse.model_validate(j, from_attributes=True) for j in jobs]


@router.post(
    "/{document_id}/jobs/{job_id}/retry",
    response_model=ProcessingJobResponse,
    summary="Retry an eligible failed processing job",
)
def retry_job(
    document_id: str,
    job_id: str,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_MANAGE)),
    db: Session = Depends(get_db),
) -> ProcessingJobResponse:
    job = db.execute(
        select(DocumentProcessingJob).where(
            DocumentProcessingJob.id == job_id,
            DocumentProcessingJob.document_id == document_id,
            DocumentProcessingJob.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if job is None:
        raise NotFoundError("Processing job not found.", code="job_not_found")
    if job.status != JobStatus.FAILED.value:
        raise ConflictError("Only failed jobs may be retried.", code="invalid_job_state")
    if job.attempts >= job.max_attempts:
        raise ConflictError(
            "Maximum retry attempts exhausted for this job.", code="max_retries_exceeded"
        )

    _audit.record(
        db,
        action="document.reprocess_requested",
        target_type="document_processing_job",
        target_id=job.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
    )
    db.flush()
    db.commit()

    updated = _get_processor(request).process_job(db, job=job)
    return ProcessingJobResponse.model_validate(updated, from_attributes=True)


@router.post(
    "/{document_id}/archive",
    response_model=DocumentResponse,
    summary="Archive a document (excludes it from normal retrieval)",
)
def archive_document(
    document_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_MANAGE)),
    db: Session = Depends(get_db),
) -> DocumentResponse:
    doc = db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.", code="document_not_found")
    doc.status = DocumentStatus.ARCHIVED.value
    doc.archived_at = _utc_now()
    _audit.record(
        db,
        action="document.archived",
        target_type="document",
        target_id=doc.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
    )
    db.flush()
    db.commit()
    return _to_doc_response(doc)


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Permanently delete a document, its versions, chunks, embeddings, and stored files",
)
def delete_document(
    document_id: str,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.DOCUMENT_DELETE)),
    db: Session = Depends(get_db),
) -> Response:
    doc = db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.", code="document_not_found")

    version_keys = [
        v.storage_key
        for v in db.execute(
            select(DocumentVersion).where(
                DocumentVersion.document_id == doc.id,
                DocumentVersion.organization_id == ctx.organization.id,
            )
        )
        .scalars()
        .all()
    ]
    all_keys = list(dict.fromkeys([doc.storage_key, *version_keys]))

    db.delete(doc)
    _audit.record(
        db,
        action="document.deleted",
        target_type="document",
        target_id=document_id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
        metadata={"storage_objects_cleaned": len(all_keys)},
    )
    db.flush()
    db.commit()

    storage = request.app.state.storage
    for key in all_keys:
        storage.delete(key)

    return Response(status_code=status.HTTP_204_NO_CONTENT)
