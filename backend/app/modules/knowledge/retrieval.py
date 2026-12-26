"""Hybrid lexical + semantic retrieval with RRF fusion, deduplication, and reranking."""

import re
import time
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.ai.embeddings import EmbeddingIdentity, EmbeddingProvider, cosine_similarity
from app.core.config import Settings
from app.core.types import CollectionStatus, DocumentStatus, RetrievalSource
from app.modules.documents.models import Document, DocumentVersion
from app.modules.knowledge.citations import CitationReference, build_citation_id
from app.modules.knowledge.evidence import EvidenceDiagnostics, EvidenceSnippet, assess_evidence
from app.modules.knowledge.models import (
    ChunkEmbedding,
    CollectionDocument,
    DocumentChunk,
    KnowledgeCollection,
)
from app.modules.knowledge.reranking import BaselineOverlapReranker, RerankCandidate, Reranker

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class RetrievalHit:
    """Single retrieved and cited evidence item with explainable ranking scores."""

    rank: int
    citation: CitationReference
    content: str
    retrieval_source: RetrievalSource
    semantic_score: float | None
    lexical_score: float | None
    fusion_score: float
    rerank_score: float
    is_active_version: bool


@dataclass(frozen=True)
class RetrievalResult:
    """Complete hybrid retrieval response with diagnostics and latency metrics."""

    query: str
    items: tuple[RetrievalHit, ...]
    diagnostics: EvidenceDiagnostics
    embedding_identity: EmbeddingIdentity | None
    reranker_name: str
    semantic_candidate_count: int
    lexical_candidate_count: int
    latency_ms: float


def _format_vector_literal(vec: tuple[float, ...]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


def _rrf_score(rank: int | None, k: int) -> float:
    if rank is None:
        return 0.0
    return 1.0 / (k + rank)


def _neighbor_key(doc_id: str, version_id: str, seq: int) -> tuple[str, str, int]:
    return (doc_id, version_id, seq)


class HybridRetrievalService:
    """Organization- and collection-scoped hybrid RAG retrieval orchestrator."""

    def __init__(
        self,
        *,
        settings: Settings,
        embedding_provider: EmbeddingProvider,
        reranker: Reranker | None = None,
    ) -> None:
        self._settings = settings
        self._embedder = embedding_provider
        self._reranker = reranker or BaselineOverlapReranker()

    def retrieve(
        self,
        session: Session,
        *,
        organization_id: str,
        query: str,
        collection_id: str | None = None,
        top_k: int | None = None,
        include_historical: bool = False,
        metadata_filters: dict[str, str] | None = None,
    ) -> RetrievalResult:
        start = time.perf_counter()
        resolved_top_k = max(1, min(top_k or self._settings.rag_default_top_k, 50))
        candidate_limit = max(resolved_top_k * 3, self._settings.rag_candidate_limit)
        rrf_k = self._settings.rag_rrf_k
        cleaned_query = query.strip()

        if not cleaned_query:
            diag = assess_evidence(
                raw_candidate_count=0,
                selected=[],
                min_score_threshold=self._settings.rag_min_score_threshold,
                duplicate_dropped_count=0,
            )
            return RetrievalResult(
                query=query,
                items=(),
                diagnostics=diag,
                embedding_identity=None,
                reranker_name=self._reranker.name,
                semantic_candidate_count=0,
                lexical_candidate_count=0,
                latency_ms=round((time.perf_counter() - start) * 1000, 2),
            )

        eligible_doc_ids = self._eligible_document_ids(
            session,
            organization_id=organization_id,
            collection_id=collection_id,
            metadata_filters=metadata_filters,
        )
        if not eligible_doc_ids:
            diag = assess_evidence(
                raw_candidate_count=0,
                selected=[],
                min_score_threshold=self._settings.rag_min_score_threshold,
                duplicate_dropped_count=0,
            )
            return RetrievalResult(
                query=query,
                items=(),
                diagnostics=diag,
                embedding_identity=None,
                reranker_name=self._reranker.name,
                semantic_candidate_count=0,
                lexical_candidate_count=0,
                latency_ms=round((time.perf_counter() - start) * 1000, 2),
            )

        is_postgres = session.get_bind().dialect.name == "postgresql"

        # 1. Lexical retrieval (multilingual 'simple' FTS on PG; token overlap on SQLite)
        lexical_ranked = self._lexical_search(
            session,
            organization_id=organization_id,
            query=cleaned_query,
            eligible_doc_ids=eligible_doc_ids,
            include_historical=include_historical,
            limit=candidate_limit,
            is_postgres=is_postgres,
        )

        # 2. Semantic retrieval (strictly scoped by embedding provider/model/dimensions)
        embed_result = self._embedder.embed_texts([cleaned_query])
        identity = embed_result.identity
        query_vec = embed_result.vectors[0]

        semantic_ranked = self._semantic_search(
            session,
            organization_id=organization_id,
            query_vec=query_vec,
            identity=identity,
            eligible_doc_ids=eligible_doc_ids,
            include_historical=include_historical,
            limit=candidate_limit,
            is_postgres=is_postgres,
        )

        # 3. Reciprocal Rank Fusion (RRF)
        sem_map: dict[str, tuple[int, float]] = {
            cid: (rank, score) for rank, (cid, score) in enumerate(semantic_ranked, start=1)
        }
        lex_map: dict[str, tuple[int, float]] = {
            cid: (rank, score) for rank, (cid, score) in enumerate(lexical_ranked, start=1)
        }
        all_chunk_ids = list(dict.fromkeys(list(sem_map.keys()) + list(lex_map.keys())))

        if not all_chunk_ids:
            diag = assess_evidence(
                raw_candidate_count=0,
                selected=[],
                min_score_threshold=self._settings.rag_min_score_threshold,
                duplicate_dropped_count=0,
            )
            return RetrievalResult(
                query=query,
                items=(),
                diagnostics=diag,
                embedding_identity=identity,
                reranker_name=self._reranker.name,
                semantic_candidate_count=len(semantic_ranked),
                lexical_candidate_count=len(lexical_ranked),
                latency_ms=round((time.perf_counter() - start) * 1000, 2),
            )

        rows = session.execute(
            select(DocumentChunk, DocumentVersion, Document)
            .join(DocumentVersion, DocumentVersion.id == DocumentChunk.version_id)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.id.in_(all_chunk_ids),
                DocumentChunk.organization_id == organization_id,
            )
        ).all()
        row_map = {chunk.id: (chunk, version, doc) for chunk, version, doc in rows}

        fused: list[tuple[str, float, float | None, float | None, RetrievalSource]] = []
        for cid in all_chunk_ids:
            if cid not in row_map:
                continue
            sem_entry = sem_map.get(cid)
            lex_entry = lex_map.get(cid)
            sem_rank, sem_score = sem_entry if sem_entry else (None, None)
            lex_rank, lex_score = lex_entry if lex_entry else (None, None)
            fusion_score = round(_rrf_score(sem_rank, rrf_k) + _rrf_score(lex_rank, rrf_k), 6)
            if sem_entry and lex_entry:
                source = RetrievalSource.BOTH
            elif sem_entry:
                source = RetrievalSource.SEMANTIC
            else:
                source = RetrievalSource.LEXICAL
            fused.append((cid, fusion_score, sem_score, lex_score, source))

        fused.sort(key=lambda item: (-item[1], item[0]))

        # 4. Exact-content deduplication + reranking
        seen_checksums: set[str] = set()
        duplicate_dropped = 0
        deduped: list[tuple[str, float, float | None, float | None, RetrievalSource]] = []
        for entry in fused:
            chunk, _, _ = row_map[entry[0]]
            if chunk.content_checksum in seen_checksums:
                duplicate_dropped += 1
                continue
            seen_checksums.add(chunk.content_checksum)
            deduped.append(entry)

        rerank_candidates = [
            RerankCandidate(
                chunk_id=entry[0],
                text=row_map[entry[0]][0].content,
                heading_path=tuple(row_map[entry[0]][0].heading_path_json or []),
                fusion_score=entry[1],
            )
            for entry in deduped
        ]
        reranked = self._reranker.rerank(cleaned_query, rerank_candidates)
        rerank_score_map = {r.chunk_id: r.rerank_score for r in reranked}
        fused_map = {e[0]: e for e in deduped}

        hits: list[RetrievalHit] = []
        snippets: list[EvidenceSnippet] = []
        for r in reranked[:resolved_top_k]:
            cid, fusion_score, sem_score, lex_score, source = fused_map[r.chunk_id]
            chunk, version, doc = row_map[cid]
            is_active = doc.current_version_id == version.id
            citation = CitationReference(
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
            hits.append(
                RetrievalHit(
                    rank=len(hits) + 1,
                    citation=citation,
                    content=chunk.content,
                    retrieval_source=source,
                    semantic_score=round(sem_score, 6) if sem_score is not None else None,
                    lexical_score=round(lex_score, 6) if lex_score is not None else None,
                    fusion_score=fusion_score,
                    rerank_score=rerank_score_map[cid],
                    is_active_version=is_active,
                )
            )
            snippets.append(
                EvidenceSnippet(
                    chunk_id=chunk.id,
                    document_id=doc.id,
                    version_id=version.id,
                    content=chunk.content,
                    content_checksum=chunk.content_checksum,
                    score=rerank_score_map[cid],
                    is_active_version=is_active,
                )
            )

        diagnostics = assess_evidence(
            raw_candidate_count=len(all_chunk_ids),
            selected=snippets,
            min_score_threshold=self._settings.rag_min_score_threshold,
            duplicate_dropped_count=duplicate_dropped,
        )
        return RetrievalResult(
            query=query,
            items=tuple(hits),
            diagnostics=diagnostics,
            embedding_identity=identity,
            reranker_name=self._reranker.name,
            semantic_candidate_count=len(semantic_ranked),
            lexical_candidate_count=len(lexical_ranked),
            latency_ms=round((time.perf_counter() - start) * 1000, 2),
        )

    def _eligible_document_ids(
        self,
        session: Session,
        *,
        organization_id: str,
        collection_id: str | None,
        metadata_filters: dict[str, str] | None,
    ) -> set[str]:
        stmt = select(Document).where(
            Document.organization_id == organization_id,
            Document.status == DocumentStatus.INDEXED.value,
        )
        if collection_id is not None:
            stmt = (
                stmt.join(CollectionDocument, CollectionDocument.document_id == Document.id)
                .join(
                    KnowledgeCollection,
                    KnowledgeCollection.id == CollectionDocument.collection_id,
                )
                .where(
                    CollectionDocument.organization_id == organization_id,
                    CollectionDocument.collection_id == collection_id,
                    KnowledgeCollection.organization_id == organization_id,
                    KnowledgeCollection.status == CollectionStatus.ACTIVE.value,
                )
            )
        docs = session.execute(stmt).scalars().all()
        if metadata_filters:
            filtered: set[str] = set()
            for doc in docs:
                meta = doc.metadata_json or {}
                if all(str(meta.get(k)) == str(v) for k, v in metadata_filters.items()):
                    filtered.add(doc.id)
            return filtered
        return {doc.id for doc in docs}

    def _lexical_search(
        self,
        session: Session,
        *,
        organization_id: str,
        query: str,
        eligible_doc_ids: set[str],
        include_historical: bool,
        limit: int,
        is_postgres: bool,
    ) -> list[tuple[str, float]]:
        if is_postgres:
            version_clause = "" if include_historical else "AND d.current_version_id = c.version_id"
            sql = text(
                f"""
                SELECT c.id,
                       ts_rank(
                           to_tsvector('simple', c.content),
                           plainto_tsquery('simple', :q)
                       ) AS score
                FROM document_chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE c.organization_id = :org_id
                  AND d.organization_id = :org_id
                  AND c.document_id = ANY(:doc_ids)
                  {version_clause}
                  AND to_tsvector('simple', c.content) @@ plainto_tsquery('simple', :q)
                ORDER BY score DESC, c.id ASC
                LIMIT :limit
                """
            )
            rows = session.execute(
                sql,
                {
                    "org_id": organization_id,
                    "doc_ids": list(eligible_doc_ids),
                    "q": query,
                    "limit": limit,
                },
            ).all()
            return [(str(row[0]), float(row[1])) for row in rows if float(row[1]) > 0.0]

        # Portable SQLite fallback (multilingual Unicode token overlap).
        query_tokens = set(_TOKEN_RE.findall(query.lower()))
        if not query_tokens:
            return []
        stmt = (
            select(DocumentChunk)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.organization_id == organization_id,
                DocumentChunk.document_id.in_(eligible_doc_ids),
            )
        )
        if not include_historical:
            stmt = stmt.where(Document.current_version_id == DocumentChunk.version_id)
        chunks = session.execute(stmt).scalars().all()
        scored: list[tuple[str, float]] = []
        for chunk in chunks:
            tokens = set(_TOKEN_RE.findall(chunk.content.lower()))
            overlap = len(query_tokens & tokens)
            if overlap > 0:
                scored.append((chunk.id, overlap / len(query_tokens)))
        scored.sort(key=lambda pair: (-pair[1], pair[0]))
        return scored[:limit]

    def _semantic_search(
        self,
        session: Session,
        *,
        organization_id: str,
        query_vec: tuple[float, ...],
        identity: EmbeddingIdentity,
        eligible_doc_ids: set[str],
        include_historical: bool,
        limit: int,
        is_postgres: bool,
    ) -> list[tuple[str, float]]:
        if is_postgres:
            version_clause = "" if include_historical else "AND d.current_version_id = e.version_id"
            sql = text(
                f"""
                SELECT e.chunk_id,
                       1.0 - (e.embedding_vec <=> CAST(:qvec AS vector)) AS score
                FROM chunk_embeddings e
                JOIN documents d ON d.id = e.document_id
                WHERE e.organization_id = :org_id
                  AND d.organization_id = :org_id
                  AND e.document_id = ANY(:doc_ids)
                  AND e.embedding_provider = :provider
                  AND e.embedding_model = :model
                  AND e.embedding_dimensions = :dims
                  AND e.embedding_vec IS NOT NULL
                  {version_clause}
                ORDER BY e.embedding_vec <=> CAST(:qvec AS vector) ASC, e.chunk_id ASC
                LIMIT :limit
                """
            )
            rows = session.execute(
                sql,
                {
                    "org_id": organization_id,
                    "doc_ids": list(eligible_doc_ids),
                    "provider": identity.provider,
                    "model": identity.model,
                    "dims": identity.dimensions,
                    "qvec": _format_vector_literal(query_vec),
                    "limit": limit,
                },
            ).all()
            return [(str(row[0]), float(row[1])) for row in rows if float(row[1]) > 0.0]

        stmt = (
            select(ChunkEmbedding)
            .join(Document, Document.id == ChunkEmbedding.document_id)
            .where(
                ChunkEmbedding.organization_id == organization_id,
                ChunkEmbedding.document_id.in_(eligible_doc_ids),
                ChunkEmbedding.embedding_provider == identity.provider,
                ChunkEmbedding.embedding_model == identity.model,
                ChunkEmbedding.embedding_dimensions == identity.dimensions,
            )
        )
        if not include_historical:
            stmt = stmt.where(Document.current_version_id == ChunkEmbedding.version_id)
        embeddings = session.execute(stmt).scalars().all()
        scored: list[tuple[str, float]] = []
        for emb in embeddings:
            sim = cosine_similarity(query_vec, emb.embedding_json)
            if sim > 0.0:
                scored.append((emb.chunk_id, sim))
        scored.sort(key=lambda pair: (-pair[1], pair[0]))
        return scored[:limit]
