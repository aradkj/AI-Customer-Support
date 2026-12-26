"""Controlled embedding model migration / reindexing preserving valid existing vectors."""

from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.ai.contracts import ProviderError
from app.core.tenant import apply_db_tenant_context
from app.core.types import AICapability, DataClassification, ProviderErrorKind, ReindexStatus
from app.modules.knowledge.models import ChunkEmbedding, DocumentChunk
from app.modules.organizations.models import Organization
from app.modules.providers.models import EmbeddingReindexJob, OrganizationAIConfig
from app.modules.providers.registry import ProviderRegistry
from app.modules.providers.router_service import evaluate_cloud_transfer


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_vector_literal(vec: tuple[float, ...]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


class EmbeddingReindexService:
    """Adds embeddings for a target model space without overwriting existing vectors."""

    def __init__(self, *, registry: ProviderRegistry) -> None:
        self._registry = registry

    def compatibility_status(
        self,
        session: Session,
        *,
        organization_id: str,
        target_provider: str,
        target_model: str,
        target_dimensions: int,
    ) -> dict[str, object]:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        total_chunks = int(
            session.execute(
                select(func.count(DocumentChunk.id)).where(
                    DocumentChunk.organization_id == organization_id
                )
            ).scalar_one()
        )
        indexed_rows = session.execute(
            select(
                ChunkEmbedding.embedding_provider,
                ChunkEmbedding.embedding_model,
                ChunkEmbedding.embedding_dimensions,
                func.count(ChunkEmbedding.id),
            )
            .where(ChunkEmbedding.organization_id == organization_id)
            .group_by(
                ChunkEmbedding.embedding_provider,
                ChunkEmbedding.embedding_model,
                ChunkEmbedding.embedding_dimensions,
            )
        ).all()
        spaces = [
            {
                "provider": r[0],
                "model": r[1],
                "dimensions": int(r[2]),
                "chunk_count": int(r[3]),
                "matches_target": (
                    r[0] == target_provider
                    and r[1] == target_model
                    and int(r[2]) == target_dimensions
                ),
            }
            for r in indexed_rows
        ]
        matching_count = sum(s["chunk_count"] for s in spaces if s["matches_target"])
        return {
            "total_chunks": total_chunks,
            "target_provider": target_provider,
            "target_model": target_model,
            "target_dimensions": target_dimensions,
            "matching_chunks": matching_count,
            "requires_reindex": total_chunks > matching_count,
            "existing_spaces": spaces,
        }

    def run_reindex(
        self,
        session: Session,
        *,
        organization: Organization,
        config: OrganizationAIConfig,
        target_provider: str,
        target_model: str,
        target_dimensions: int,
        requested_by_user_id: str | None,
        classification: DataClassification | None = DataClassification.INTERNAL,
        batch_size: int = 32,
    ) -> EmbeddingReindexJob:
        org_id = organization.id
        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)

        provider = self._registry.get(target_provider)
        if provider is None or not provider.capabilities.supports(AICapability.EMBEDDING):
            raise ProviderError(
                f"Provider '{target_provider}' does not support embeddings.",
                kind=ProviderErrorKind.CAPABILITY_UNSUPPORTED,
                provider_id=target_provider,
                status_code=400,
            )

        if provider.locality.value == "cloud":
            cloud_ok, reason = evaluate_cloud_transfer(
                organization=organization,
                classification=classification,
            )
            if not cloud_ok:
                raise ProviderError(
                    f"Cloud reindexing blocked by policy: {reason}",
                    kind=ProviderErrorKind.POLICY_REJECTED,
                    provider_id=target_provider,
                    status_code=403,
                )

        chunks = (
            session.execute(select(DocumentChunk).where(DocumentChunk.organization_id == org_id))
            .scalars()
            .all()
        )
        already_indexed = {
            row[0]
            for row in session.execute(
                select(ChunkEmbedding.chunk_id).where(
                    ChunkEmbedding.organization_id == org_id,
                    ChunkEmbedding.embedding_provider == target_provider,
                    ChunkEmbedding.embedding_model == target_model,
                    ChunkEmbedding.embedding_dimensions == target_dimensions,
                )
            ).all()
        }
        pending_chunks = [c for c in chunks if c.id not in already_indexed]

        job = EmbeddingReindexJob(
            organization_id=org_id,
            target_provider=target_provider,
            target_model=target_model,
            target_dimensions=target_dimensions,
            status=ReindexStatus.RUNNING.value,
            total_chunks=len(pending_chunks),
            requested_by_user_id=requested_by_user_id,
            started_at=_utc_now(),
        )
        session.add(job)
        session.flush()
        job_id = job.id

        is_postgres = session.get_bind().dialect.name == "postgresql"
        processed = 0
        try:
            for start in range(0, len(pending_chunks), max(1, batch_size)):
                batch = pending_chunks[start : start + batch_size]
                embed_result = provider.embed(  # type: ignore[attr-defined]
                    [c.content for c in batch],
                    model=target_model,
                    dimensions=target_dimensions,
                )
                for chunk, vec in zip(batch, embed_result.vectors, strict=True):
                    emb = ChunkEmbedding(
                        organization_id=org_id,
                        chunk_id=chunk.id,
                        document_id=chunk.document_id,
                        version_id=chunk.version_id,
                        embedding_provider=target_provider,
                        embedding_model=target_model,
                        embedding_dimensions=target_dimensions,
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
                    processed += 1
            job.processed_chunks = processed
            job.status = ReindexStatus.SUCCEEDED.value
            job.completed_at = _utc_now()
            session.flush()
            session.commit()
            return job
        except Exception as exc:
            session.rollback()
            apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
            re_job = session.get(EmbeddingReindexJob, job_id)
            if re_job is not None:
                re_job.status = ReindexStatus.FAILED.value
                re_job.processed_chunks = processed
                re_job.failed_chunks = len(pending_chunks) - processed
                re_job.error_message = f"Reindex failed: {type(exc).__name__}"[:500]
                re_job.completed_at = _utc_now()
                session.flush()
                session.commit()
                return re_job
            raise
