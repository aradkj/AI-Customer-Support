"""Document ingestion & processing pipeline with bounded retries and safe failure semantics."""

import logging
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.ai.embeddings import EmbeddingProvider
from app.core.config import Settings
from app.core.errors import AppError
from app.core.tenant import apply_db_tenant_context
from app.core.types import DocumentStatus, JobStatus, VersionProcessingStatus
from app.infrastructure.parsers import parse_document
from app.infrastructure.storage import StorageBackend
from app.modules.documents.models import Document, DocumentProcessingJob, DocumentVersion
from app.modules.knowledge.chunking import chunk_document
from app.modules.knowledge.models import ChunkEmbedding, DocumentChunk

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_vector_literal(vec: tuple[float, ...]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


class DocumentProcessor:
    """Executes Parse → Chunk → Embed → Persist → Verify → Mark Indexed idempotently.

    Never destroys a prior valid indexed version if processing a new version fails.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        storage: StorageBackend,
        embedding_provider: EmbeddingProvider,
    ) -> None:
        self._settings = settings
        self._storage = storage
        self._embedder = embedding_provider

    def process_job(self, session: Session, *, job: DocumentProcessingJob) -> DocumentProcessingJob:
        """Run a processing job synchronously in a bounded transaction-safe manner."""
        if job.status == JobStatus.SUCCEEDED.value:
            return job
        if job.attempts >= job.max_attempts:
            return job

        start = time.perf_counter()
        now = _utc_now()
        # Snapshot identifiers before any flush/rollback can expire ORM state under RLS.
        job_id = job.id
        org_id = job.organization_id
        doc_id = job.document_id
        version_id = job.version_id
        # Bind strict org-scoped RLS context for this processing transaction.
        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
        doc = session.execute(
            select(Document).where(
                Document.id == doc_id,
                Document.organization_id == org_id,
            )
        ).scalar_one_or_none()
        version = session.execute(
            select(DocumentVersion).where(
                DocumentVersion.id == version_id,
                DocumentVersion.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if doc is None or version is None:
            job.status = JobStatus.FAILED.value
            job.error_code = "missing_document"
            job.error_message = "Document or version record no longer exists."
            job.completed_at = now
            session.flush()
            session.commit()
            return job

        job.status = JobStatus.RUNNING.value
        job.attempts += 1
        attempts_count = job.attempts
        job.started_at = now
        job.error_code = None
        job.error_message = None
        version.parsing_status = VersionProcessingStatus.PROCESSING.value
        version.indexing_status = VersionProcessingStatus.PROCESSING.value
        if doc.current_version_id is None:
            doc.status = DocumentStatus.PROCESSING.value
        session.flush()

        try:
            # 1. Load bytes from storage
            raw_bytes = self._storage.get_bytes(version.storage_key)

            # 2. Extract structured content using the VERSION's actual extension
            version_ext = Path(version.storage_key).suffix.lower() or doc.file_extension
            extracted = parse_document(
                extension=version_ext,
                data=raw_bytes,
                max_docx_uncompressed_bytes=self._settings.max_docx_uncompressed_mb * 1024 * 1024,
            )
            version.parser_name = extracted.parser_name
            version.parser_version = extracted.parser_version
            version.page_count = extracted.page_count
            version.block_count = extracted.total_blocks
            version.parsing_status = VersionProcessingStatus.INDEXED.value

            # 3. Deterministic structure-aware chunking
            chunk_drafts = chunk_document(
                extracted,
                max_chars=self._settings.chunk_max_chars,
                overlap_chars=self._settings.chunk_overlap_chars,
                max_chunks=self._settings.max_document_chunks,
            )
            if not chunk_drafts:
                raise AppError(
                    "Document contains no extractable text content.",
                    code="no_extractable_text",
                )

            # 4. Generate & validate embeddings BEFORE writing chunks/vectors
            embed_result = self._embedder.embed_texts([c.content for c in chunk_drafts])
            identity = embed_result.identity

            # 5. Idempotently replace chunks/embeddings ONLY for THIS version
            existing_chunks = (
                session.execute(
                    select(DocumentChunk).where(
                        DocumentChunk.version_id == version.id,
                        DocumentChunk.organization_id == job.organization_id,
                    )
                )
                .scalars()
                .all()
            )
            for existing in existing_chunks:
                session.delete(existing)
            session.flush()

            is_postgres = session.get_bind().dialect.name == "postgresql"
            for draft, vec in zip(chunk_drafts, embed_result.vectors, strict=True):
                chunk = DocumentChunk(
                    organization_id=doc.organization_id,
                    document_id=doc.id,
                    version_id=version.id,
                    sequence=draft.sequence,
                    content=draft.content,
                    content_checksum=draft.content_checksum,
                    heading_path_json=list(draft.heading_path),
                    page_number=draft.page_number,
                    char_count=draft.char_count,
                    token_estimate=draft.token_estimate,
                    strategy=draft.strategy,
                    strategy_version=draft.strategy_version,
                    metadata_json=draft.metadata,
                )
                session.add(chunk)
                session.flush()

                emb = ChunkEmbedding(
                    organization_id=doc.organization_id,
                    chunk_id=chunk.id,
                    document_id=doc.id,
                    version_id=version.id,
                    embedding_provider=identity.provider,
                    embedding_model=identity.model,
                    embedding_dimensions=identity.dimensions,
                    embedding_json=list(vec),
                )
                session.add(emb)
                session.flush()

                if is_postgres:
                    session.execute(
                        text(
                            "UPDATE chunk_embeddings "
                            "SET embedding_vec = CAST(:vec AS vector) "
                            "WHERE id = :id"
                        ),
                        {"vec": _format_vector_literal(vec), "id": emb.id},
                    )

            # 6. Mark version and logical document as indexed (atomic promotion)
            completed = _utc_now()
            version.chunk_count = len(chunk_drafts)
            version.indexing_status = VersionProcessingStatus.INDEXED.value
            version.error_message = None
            version.processed_at = completed

            doc.current_version_id = version.id
            doc.current_version_number = version.version_number
            doc.status = DocumentStatus.INDEXED.value
            doc.error_message = None

            job.status = JobStatus.SUCCEEDED.value
            job.completed_at = completed
            session.flush()
            session.commit()

            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            logger.info(
                "Document processing succeeded",
                extra={
                    "org_id": doc.organization_id,
                    "document_id": doc.id,
                    "version_id": version.id,
                    "chunk_count": len(chunk_drafts),
                    "duration_ms": duration_ms,
                },
            )
            return job

        except Exception as exc:
            session.rollback()
            err_code = exc.code if isinstance(exc, AppError) else type(exc).__name__
            err_msg = exc.message if isinstance(exc, AppError) else f"Processing failed: {err_code}"
            failed_at = _utc_now()

            # Re-apply tenant context for PostgreSQL RLS after rollback!
            apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
            re_job = session.get(DocumentProcessingJob, job_id)
            re_version = session.get(DocumentVersion, version_id)
            re_doc = session.get(Document, doc_id)

            if re_job is not None:
                re_job.status = JobStatus.FAILED.value
                re_job.attempts = attempts_count
                re_job.error_code = err_code[:64]
                re_job.error_message = err_msg[:500]
                re_job.completed_at = failed_at
            if re_version is not None:
                if re_version.parsing_status != VersionProcessingStatus.INDEXED.value:
                    re_version.parsing_status = VersionProcessingStatus.FAILED.value
                re_version.indexing_status = VersionProcessingStatus.FAILED.value
                re_version.error_message = err_msg[:500]
                re_version.processed_at = failed_at
            if re_doc is not None and re_doc.current_version_id is None:
                # Preserve prior valid indexed version if one already exists!
                re_doc.status = DocumentStatus.FAILED.value
                re_doc.error_message = err_msg[:500]

            session.flush()
            session.commit()
            logger.warning(
                "Document processing failed",
                extra={
                    "org_id": org_id,
                    "document_id": doc_id,
                    "version_id": version_id,
                    "error_code": err_code,
                },
            )
            return re_job or job
