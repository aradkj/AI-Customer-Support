"""Controlled embedding model migration / reindexing preserving valid existing vectors.

Security invariants enforced on BOTH API and direct service calls:
- Missing classification stays ``None`` (never silently promoted to ``INTERNAL``).
- Provider must exist, be configured, be enabled in ``ProviderRegistry``, support embeddings,
  and satisfy organization ``allowed_providers_json`` and ``allowed_models_json``.
- Cloud providers are evaluated through ``evaluate_cloud_transfer`` before any dispatch.
- Existing valid embeddings are never deleted before replacement vectors are validated.
- Returned vector count, exact dimensions, and finiteness are validated per batch.
- Job row is persisted before the batch loop so rollback never erases failure records.
"""

from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.ai.contracts import ProviderError
from app.ai.embeddings import validate_vectors
from app.core.errors import ValidationAppError
from app.core.tenant import apply_db_tenant_context
from app.core.types import (
    AICapability,
    AuditOutcome,
    DataClassification,
    ProviderErrorKind,
    ProviderLocality,
    ReindexStatus,
)
from app.modules.audit.service import AuditService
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

    def __init__(
        self,
        *,
        registry: ProviderRegistry,
        audit_service: AuditService | None = None,
    ) -> None:
        self._registry = registry
        self._audit = audit_service or AuditService()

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
        classification: DataClassification | None = None,
        batch_size: int = 32,
    ) -> EmbeddingReindexJob:
        org_id = organization.id
        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)

        if target_dimensions < 1 or target_dimensions > 4096:
            raise ValidationAppError(
                "target_dimensions must be between 1 and 4096.",
                code="invalid_embedding_dimensions",
            )

        def _deny(action: str, reason: str, kind: ProviderErrorKind, status_code: int) -> None:
            self._audit.record_and_commit(
                session,
                action=action,
                target_type="embedding_reindex",
                organization_id=org_id,
                actor_user_id=requested_by_user_id,
                outcome=AuditOutcome.DENIED,
                metadata={
                    "target_provider": target_provider,
                    "target_model": target_model,
                    "target_dimensions": target_dimensions,
                    "classification": classification.value if classification else None,
                    "reason": reason,
                },
            )
            raise ProviderError(
                reason, kind=kind, provider_id=target_provider, status_code=status_code
            )

        provider = self._registry.get(target_provider)
        if provider is None:
            _deny(
                "ai_reindex.authz_denied",
                f"Provider '{target_provider}' is not registered.",
                ProviderErrorKind.MODEL_NOT_FOUND,
                404,
            )
        assert provider is not None

        if not provider.configured or not self._registry.is_enabled(target_provider):
            _deny(
                "ai_reindex.authz_denied",
                f"Provider '{target_provider}' is disabled or not configured.",
                ProviderErrorKind.UNAVAILABLE,
                503,
            )

        if not provider.capabilities.supports(AICapability.EMBEDDING):
            _deny(
                "ai_reindex.authz_denied",
                f"Provider '{target_provider}' does not support embeddings.",
                ProviderErrorKind.CAPABILITY_UNSUPPORTED,
                400,
            )

        allowed_providers = set(config.allowed_providers_json or ())
        if target_provider not in allowed_providers:
            _deny(
                "ai_reindex.authz_denied",
                f"Provider '{target_provider}' is not allowed for this organization.",
                ProviderErrorKind.POLICY_REJECTED,
                403,
            )

        allowed_models = set(config.allowed_models_json or ())
        if allowed_models and target_model not in allowed_models:
            _deny(
                "ai_reindex.authz_denied",
                f"Model '{target_model}' is not allowed for this organization.",
                ProviderErrorKind.POLICY_REJECTED,
                403,
            )

        if provider.locality == ProviderLocality.CLOUD:
            cloud_ok, reason = evaluate_cloud_transfer(
                organization=organization,
                classification=classification,
            )
            if not cloud_ok:
                _deny(
                    "ai_reindex.policy_rejected",
                    f"Cloud reindexing blocked by policy: {reason}",
                    ProviderErrorKind.POLICY_REJECTED,
                    403,
                )

        # Fail-closed model-level embedding compatibility check (provider capability != model).
        model_descriptor = self._registry.get_model(target_provider, target_model)
        if model_descriptor is None:
            _deny(
                "ai_reindex.authz_denied",
                (
                    f"Model '{target_model}' is not registered or discovered for "
                    f"provider '{target_provider}'."
                ),
                ProviderErrorKind.MODEL_NOT_FOUND,
                404,
            )
        assert model_descriptor is not None

        if model_descriptor.provider_id != target_provider:
            _deny(
                "ai_reindex.authz_denied",
                f"Model '{target_model}' does not belong to provider '{target_provider}'.",
                ProviderErrorKind.INVALID_REQUEST,
                400,
            )
        if AICapability.EMBEDDING not in model_descriptor.capabilities:
            _deny(
                "ai_reindex.authz_denied",
                f"Model '{target_model}' does not declare embedding capability.",
                ProviderErrorKind.CAPABILITY_UNSUPPORTED,
                400,
            )
        if model_descriptor.embedding_dimensions is None:
            _deny(
                "ai_reindex.authz_denied",
                (
                    f"Embedding dimensions for model '{target_model}' are unverified; "
                    "declare exact dimensions in model metadata before reindexing."
                ),
                ProviderErrorKind.INVALID_REQUEST,
                400,
            )
        if model_descriptor.embedding_dimensions != target_dimensions:
            _deny(
                "ai_reindex.authz_denied",
                (
                    f"Model '{target_model}' supports {model_descriptor.embedding_dimensions} "
                    f"dimensions, not {target_dimensions}."
                ),
                ProviderErrorKind.INVALID_REQUEST,
                400,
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

        # Commit job row BEFORE embedding loop so rollbacks never lose failure tracking.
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
        self._audit.record(
            session,
            action="ai_reindex.requested",
            target_type="embedding_reindex_job",
            target_id=job_id,
            organization_id=org_id,
            actor_user_id=requested_by_user_id,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "target_provider": target_provider,
                "target_model": target_model,
                "target_dimensions": target_dimensions,
                "total_chunks": len(pending_chunks),
                "classification": classification.value if classification else None,
            },
        )
        session.flush()
        session.commit()

        is_postgres = session.get_bind().dialect.name == "postgresql"
        processed = 0
        # Snapshot chunk metadata so rollback never triggers lazy reloads under RLS.
        chunk_snapshots = [(c.id, c.document_id, c.version_id, c.content) for c in pending_chunks]

        try:
            for start in range(0, len(chunk_snapshots), max(1, batch_size)):
                batch = chunk_snapshots[start : start + batch_size]
                embed_result = provider.embed(  # type: ignore[attr-defined]
                    [item[3] for item in batch],
                    model=target_model,
                    dimensions=target_dimensions,
                )
                # Validate returned embedding identity is verified and matches requested space.
                ident = embed_result.identity
                if not ident.identity_verified:
                    raise ProviderError(
                        "Provider did not verify the executed embedding model identity.",
                        kind=ProviderErrorKind.INVALID_RESPONSE,
                        provider_id=target_provider,
                    )
                if (
                    ident.provider != target_provider
                    or ident.model != target_model
                    or ident.dimensions != target_dimensions
                ):
                    raise ProviderError(
                        "Provider returned mismatched embedding identity.",
                        kind=ProviderErrorKind.INVALID_RESPONSE,
                        provider_id=target_provider,
                    )
                validated_vecs = validate_vectors(
                    embed_result.vectors,
                    expected_count=len(batch),
                    expected_dimensions=target_dimensions,
                )

                apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
                for (chunk_id, doc_id, version_id, _content), vec in zip(
                    batch, validated_vecs, strict=True
                ):
                    emb = ChunkEmbedding(
                        organization_id=org_id,
                        chunk_id=chunk_id,
                        document_id=doc_id,
                        version_id=version_id,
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

                # Persist bounded batch atomically and update progress safely.
                active_job = session.get(EmbeddingReindexJob, job_id)
                if active_job is not None:
                    active_job.processed_chunks = processed
                session.flush()
                session.commit()

            apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
            final_job = session.get(EmbeddingReindexJob, job_id)
            assert final_job is not None
            final_job.processed_chunks = processed
            final_job.status = ReindexStatus.SUCCEEDED.value
            final_job.completed_at = _utc_now()
            self._audit.record(
                session,
                action="ai_reindex.succeeded",
                target_type="embedding_reindex_job",
                target_id=job_id,
                organization_id=org_id,
                actor_user_id=requested_by_user_id,
                outcome=AuditOutcome.SUCCESS,
                metadata={
                    "target_provider": target_provider,
                    "target_model": target_model,
                    "processed_chunks": processed,
                },
            )
            session.flush()
            session.commit()
            return final_job
        except Exception as exc:
            session.rollback()
            apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
            re_job = session.get(EmbeddingReindexJob, job_id)
            if re_job is not None:
                re_job.status = ReindexStatus.FAILED.value
                re_job.processed_chunks = processed
                re_job.failed_chunks = len(chunk_snapshots) - processed
                re_job.error_message = f"Reindex failed: {type(exc).__name__}"[:500]
                re_job.completed_at = _utc_now()
                self._audit.record(
                    session,
                    action="ai_reindex.failed",
                    target_type="embedding_reindex_job",
                    target_id=job_id,
                    organization_id=org_id,
                    actor_user_id=requested_by_user_id,
                    outcome=AuditOutcome.FAILURE,
                    metadata={
                        "target_provider": target_provider,
                        "target_model": target_model,
                        "processed_chunks": processed,
                        "failed_chunks": len(chunk_snapshots) - processed,
                        "error_type": type(exc).__name__,
                    },
                )
                session.flush()
                session.commit()
                return re_job
            raise
