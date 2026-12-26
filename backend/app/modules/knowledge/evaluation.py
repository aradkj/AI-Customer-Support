"""Repeatable retrieval evaluation harness computing Recall@K, Precision@K, MRR, nDCG@K."""

import math
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.modules.knowledge.citations import CitationService
from app.modules.knowledge.retrieval import HybridRetrievalService


@dataclass(frozen=True)
class EvaluationCase:
    """Single labeled retrieval evaluation query."""

    case_id: str
    query: str
    expected_document_ids: frozenset[str]
    expect_insufficient: bool = False
    collection_id: str | None = None
    label: str = "standard"


@dataclass(frozen=True)
class EvaluationMetrics:
    """Aggregate retrieval quality and safety metrics."""

    case_count: int
    supported_case_count: int
    k: int
    recall_at_k: float
    precision_at_k: float
    mrr: float
    ndcg_at_k: float
    citation_validity_rate: float
    tenant_isolation_violations: int
    unsupported_correctly_flagged: int
    unsupported_total: int
    duplicate_ratio: float


def _dcg(relevances: list[int]) -> float:
    return sum((rel / math.log2(idx + 2)) for idx, rel in enumerate(relevances))


def evaluate_retrieval(
    session: Session,
    *,
    retrieval_service: HybridRetrievalService,
    citation_service: CitationService,
    organization_id: str,
    cases: list[EvaluationCase],
    k: int = 5,
) -> EvaluationMetrics:
    """Run repeatable evaluation over labeled queries and compute IR & safety metrics."""
    recalls: list[float] = []
    precisions: list[float] = []
    rrs: list[float] = []
    ndcgs: list[float] = []

    total_citations = 0
    valid_citations = 0
    tenant_violations = 0
    unsupported_total = 0
    unsupported_flagged = 0
    total_dup_ratios: list[float] = []

    for case in cases:
        result = retrieval_service.retrieve(
            session,
            organization_id=organization_id,
            query=case.query,
            collection_id=case.collection_id,
            top_k=k,
        )
        total_dup_ratios.append(result.diagnostics.duplicate_ratio)

        # Verify every citation belongs strictly to the caller's organization and resolves.
        for hit in result.items:
            total_citations += 1
            if hit.citation.organization_id != organization_id:
                tenant_violations += 1
            try:
                resolved = citation_service.resolve(
                    session,
                    organization_id=organization_id,
                    citation_id=hit.citation.citation_id,
                )
                if resolved.citation.organization_id == organization_id:
                    valid_citations += 1
            except Exception:
                pass

        if case.expect_insufficient:
            unsupported_total += 1
            if not result.diagnostics.is_sufficient:
                unsupported_flagged += 1
            continue

        retrieved_doc_ids = [hit.citation.document_id for hit in result.items]
        relevances = [
            1 if doc_id in case.expected_document_ids else 0 for doc_id in retrieved_doc_ids
        ]
        hits_unique = len(set(retrieved_doc_ids) & case.expected_document_ids)
        recalls.append(hits_unique / max(1, len(case.expected_document_ids)))
        precisions.append(sum(relevances) / max(1, k))

        rr = 0.0
        for idx, rel in enumerate(relevances, start=1):
            if rel:
                rr = 1.0 / idx
                break
        rrs.append(rr)

        ideal_rels = [1] * min(k, len(case.expected_document_ids))
        idcg = _dcg(ideal_rels)
        ndcgs.append(_dcg(relevances) / idcg if idcg > 0 else 0.0)

    n_sup = len(recalls) or 1
    return EvaluationMetrics(
        case_count=len(cases),
        supported_case_count=len(recalls),
        k=k,
        recall_at_k=round(sum(recalls) / n_sup, 4),
        precision_at_k=round(sum(precisions) / n_sup, 4),
        mrr=round(sum(rrs) / n_sup, 4),
        ndcg_at_k=round(sum(ndcgs) / n_sup, 4),
        citation_validity_rate=round(valid_citations / total_citations, 4)
        if total_citations
        else 1.0,
        tenant_isolation_violations=tenant_violations,
        unsupported_correctly_flagged=unsupported_flagged,
        unsupported_total=unsupported_total,
        duplicate_ratio=round(sum(total_dup_ratios) / max(1, len(total_dup_ratios)), 4),
    )
