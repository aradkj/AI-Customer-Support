"""Reranking interface and deterministic baseline reranker."""

import re
from dataclasses import dataclass
from typing import Protocol

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class RerankCandidate:
    """Candidate passed to a reranker with its original retrieval fusion score."""

    chunk_id: str
    text: str
    heading_path: tuple[str, ...]
    fusion_score: float


@dataclass(frozen=True)
class RerankResult:
    """Reranking output preserving the separate reranker score."""

    chunk_id: str
    rerank_score: float


class Reranker(Protocol):
    """Vendor-neutral reranker protocol (baseline now, cross-encoder later)."""

    name: str

    def rerank(self, query: str, candidates: list[RerankCandidate]) -> list[RerankResult]: ...


class BaselineOverlapReranker:
    """Deterministic reranker boosting query-term coverage and heading alignment.

    Requires no external model. Always preserves original retrieval scores separately.
    """

    name = "baseline_overlap_v1"

    def rerank(self, query: str, candidates: list[RerankCandidate]) -> list[RerankResult]:
        query_tokens = set(_TOKEN_RE.findall(query.lower()))
        results: list[RerankResult] = []
        for cand in candidates:
            if not query_tokens:
                score = cand.fusion_score
            else:
                text_tokens = set(_TOKEN_RE.findall(cand.text.lower()))
                heading_tokens = set(_TOKEN_RE.findall(" ".join(cand.heading_path).lower()))
                text_overlap = len(query_tokens & text_tokens) / len(query_tokens)
                heading_overlap = len(query_tokens & heading_tokens) / len(query_tokens)
                score = round(
                    (0.55 * cand.fusion_score) + (0.30 * text_overlap) + (0.15 * heading_overlap),
                    6,
                )
            results.append(RerankResult(chunk_id=cand.chunk_id, rerank_score=score))
        results.sort(key=lambda r: (-r.rerank_score, r.chunk_id))
        return results
