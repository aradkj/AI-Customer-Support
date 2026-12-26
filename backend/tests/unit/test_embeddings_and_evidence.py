"""Unit tests for embeddings validation, reranking, and evidence conflict diagnostics."""

import math

import pytest

from app.ai.embeddings import (
    DeterministicTestEmbeddingProvider,
    UnconfiguredEmbeddingProvider,
    cosine_similarity,
    validate_vectors,
)
from app.core.errors import ExternalServiceError, ValidationAppError
from app.modules.knowledge.evidence import EvidenceSnippet, assess_evidence
from app.modules.knowledge.reranking import BaselineOverlapReranker, RerankCandidate


@pytest.mark.unit
def test_embedding_validation_rejects_bad_dimensions_and_non_finite() -> None:
    with pytest.raises(ValidationAppError):
        validate_vectors([[1.0, 2.0]], expected_count=1, expected_dimensions=3)
    with pytest.raises(ValidationAppError):
        validate_vectors([[1.0, math.nan, 0.0]], expected_count=1, expected_dimensions=3)
    with pytest.raises(ValidationAppError):
        validate_vectors([[1.0, math.inf, 0.0]], expected_count=1, expected_dimensions=3)
    with pytest.raises(ValidationAppError):
        validate_vectors([], expected_count=1, expected_dimensions=3)


@pytest.mark.unit
def test_unconfigured_embedder_fails_honestly_and_test_embedder_normalizes() -> None:
    with pytest.raises(ExternalServiceError) as exc_info:
        UnconfiguredEmbeddingProvider().embed_texts(["hello"])
    assert exc_info.value.code == "embedding_provider_unavailable"

    embedder = DeterministicTestEmbeddingProvider(dimensions=32)
    res = embedder.embed_texts(["refund policy 30 days", "refund window 30 days"])
    assert res.identity.dimensions == 32
    sim = cosine_similarity(res.vectors[0], res.vectors[1])
    assert sim > 0.3


@pytest.mark.unit
def test_baseline_reranker_and_conflict_diagnostics() -> None:
    reranker = BaselineOverlapReranker()
    ranked = reranker.rerank(
        "refund policy",
        [
            RerankCandidate("c1", "general account settings", ("Account",), 0.03),
            RerankCandidate("c2", "full refund policy within 30 days", ("Refund Policy",), 0.03),
        ],
    )
    assert ranked[0].chunk_id == "c2"

    diag = assess_evidence(
        raw_candidate_count=2,
        selected=[
            EvidenceSnippet("c1", "d1", "v1", "Our refund window is 30 days.", "h1", 0.4, True),
            EvidenceSnippet("c2", "d2", "v2", "Our refund window is 14 days.", "h2", 0.35, True),
        ],
        min_score_threshold=0.01,
        duplicate_dropped_count=1,
    )
    assert diag.is_sufficient is True
    assert diag.source_diversity == 2
    assert len(diag.conflicts) == 1
    assert diag.conflicts[0].attribute == "refund"

    empty_diag = assess_evidence(
        raw_candidate_count=0,
        selected=[],
        min_score_threshold=0.01,
        duplicate_dropped_count=0,
    )
    assert empty_diag.is_sufficient is False
    assert empty_diag.insufficient_reason is not None
