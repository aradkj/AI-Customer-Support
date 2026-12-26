"""Embedding provider interface, vector validation, Ollama adapter, and test double."""

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.core.errors import ExternalServiceError, ValidationAppError


@dataclass(frozen=True)
class EmbeddingIdentity:
    """Identifies the embedding space and whether identity was provider-verified."""

    provider: str
    model: str
    dimensions: int
    identity_verified: bool = False
    identity_source: str = "request_declared"
    reported_model: str | None = None


def _models_match(requested: str, reported: str, *, allow_ollama_latest: bool = False) -> bool:
    req = requested.strip()
    rep = reported.strip()
    if rep == req:
        return True
    return bool(allow_ollama_latest and ":" not in req and rep == f"{req}:latest")


@dataclass(frozen=True)
class EmbeddingBatchResult:
    """Validated embedding batch output."""

    identity: EmbeddingIdentity
    vectors: tuple[tuple[float, ...], ...]


class EmbeddingProvider(Protocol):
    """Minimal vendor-neutral embedding provider contract."""

    @property
    def identity(self) -> EmbeddingIdentity: ...

    def embed_texts(self, texts: list[str]) -> EmbeddingBatchResult: ...


def validate_vectors(
    vectors: list[list[float]] | tuple[tuple[float, ...], ...],
    *,
    expected_count: int,
    expected_dimensions: int,
) -> tuple[tuple[float, ...], ...]:
    """Validate batch count, exact vector dimensions, and finite numeric values."""
    if len(vectors) != expected_count:
        raise ValidationAppError(
            f"Embedding count mismatch: expected {expected_count}, got {len(vectors)}.",
            code="embedding_validation_error",
        )
    validated: list[tuple[float, ...]] = []
    for vec in vectors:
        if len(vec) != expected_dimensions:
            raise ValidationAppError(
                f"Embedding dimension mismatch: expected {expected_dimensions}, got {len(vec)}.",
                code="embedding_dimension_mismatch",
            )
        floats = tuple(float(v) for v in vec)
        if any(not math.isfinite(v) for v in floats):
            raise ValidationAppError(
                "Embedding vector contains non-finite numeric values.",
                code="embedding_validation_error",
            )
        validated.append(floats)
    return tuple(validated)


def cosine_similarity(
    a: tuple[float, ...] | list[float], b: tuple[float, ...] | list[float]
) -> float:
    """Compute cosine similarity between two equal-dimension vectors."""
    if len(a) != len(b):
        raise ValidationAppError(
            "Cannot compare vectors with different dimensions.",
            code="embedding_dimension_mismatch",
        )
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class UnconfiguredEmbeddingProvider:
    """Honest fallback when no live embedding model is configured."""

    def __init__(self, *, model: str = "unconfigured", dimensions: int = 768) -> None:
        self._identity = EmbeddingIdentity(
            provider="unconfigured", model=model, dimensions=dimensions
        )

    @property
    def identity(self) -> EmbeddingIdentity:
        return self._identity

    def embed_texts(self, texts: list[str]) -> EmbeddingBatchResult:
        raise ExternalServiceError(
            "No embedding provider is configured. Configure EMBEDDING_PROVIDER=ollama and "
            "pull an embedding model such as 'nomic-embed-text'.",
            code="embedding_provider_unavailable",
        )


class OllamaEmbeddingProvider:
    """Ollama-compatible local embedding adapter calling ``POST /api/embed``.

    Never logs raw document content. Fails explicitly if the requested model is missing
    or returns vectors of an unexpected dimension.
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        dimensions: int,
        timeout_seconds: float = 30.0,
        batch_size: int = 32,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._identity = EmbeddingIdentity(provider="ollama", model=model, dimensions=dimensions)
        self._timeout = timeout_seconds
        self._batch_size = max(1, batch_size)

    @property
    def identity(self) -> EmbeddingIdentity:
        return self._identity

    def embed_texts(self, texts: list[str]) -> EmbeddingBatchResult:
        if not texts:
            return EmbeddingBatchResult(identity=self._identity, vectors=())

        all_vectors: list[tuple[float, ...]] = []
        reported_models: set[str] = set()
        with httpx.Client(timeout=self._timeout) as client:
            for start in range(0, len(texts), self._batch_size):
                batch = texts[start : start + self._batch_size]
                try:
                    resp = client.post(
                        f"{self._base_url}/api/embed",
                        json={"model": self._identity.model, "input": batch},
                    )
                except httpx.HTTPError as exc:
                    raise ExternalServiceError(
                        f"Ollama embedding request failed: {type(exc).__name__}.",
                        code="embedding_provider_unavailable",
                    ) from exc

                if resp.status_code != 200:
                    raise ExternalServiceError(
                        f"Ollama embedding model '{self._identity.model}' unavailable "
                        f"(HTTP {resp.status_code}).",
                        code="embedding_provider_unavailable",
                    )

                data = resp.json()
                reported = data.get("model")
                if isinstance(reported, str) and reported.strip():
                    if not _models_match(self._identity.model, reported, allow_ollama_latest=True):
                        raise ValidationAppError(
                            f"Ollama reported mismatched embedding model '{reported}' "
                            f"(expected '{self._identity.model}').",
                            code="model_identity_mismatch",
                        )
                    reported_models.add(reported.strip())

                raw_embeddings = data.get("embeddings")
                if not isinstance(raw_embeddings, list):
                    raise ExternalServiceError(
                        "Ollama embedding response missing 'embeddings' list.",
                        code="embedding_invalid_response",
                    )
                validated = validate_vectors(
                    raw_embeddings,
                    expected_count=len(batch),
                    expected_dimensions=self._identity.dimensions,
                )
                all_vectors.extend(validated)

        if reported_models:
            identity = EmbeddingIdentity(
                provider=self._identity.provider,
                model=self._identity.model,
                dimensions=self._identity.dimensions,
                identity_verified=True,
                identity_source="provider_response",
                reported_model=sorted(reported_models)[0],
            )
        else:
            identity = EmbeddingIdentity(
                provider=self._identity.provider,
                model=self._identity.model,
                dimensions=self._identity.dimensions,
                identity_verified=False,
                identity_source="request_declared",
                reported_model=None,
            )
        return EmbeddingBatchResult(identity=identity, vectors=tuple(all_vectors))


_WORD_RE = re.compile(r"\w+", re.UNICODE)


class DeterministicTestEmbeddingProvider:
    """Deterministic hashed bag-of-tokens embedder STRICTLY for unit/CI tests.

    Do NOT use in production or claim these vectors prove real semantic retrieval quality.
    """

    def __init__(self, *, dimensions: int = 64) -> None:
        self._identity = EmbeddingIdentity(
            provider="deterministic_test",
            model="hashed-bow-v1",
            dimensions=dimensions,
        )

    @property
    def identity(self) -> EmbeddingIdentity:
        return self._identity

    def embed_texts(self, texts: list[str]) -> EmbeddingBatchResult:
        if not texts:
            return EmbeddingBatchResult(identity=self._identity, vectors=())

        dims = self._identity.dimensions
        vectors: list[tuple[float, ...]] = []
        for text in texts:
            bucket = [0.0] * dims
            tokens = _WORD_RE.findall(text.lower())
            for token in tokens:
                digest = hashlib.sha256(token.encode("utf-8")).digest()
                idx = int.from_bytes(digest[:4], "big") % dims
                sign = 1.0 if digest[4] % 2 == 0 else -1.0
                bucket[idx] += sign
            norm = math.sqrt(sum(v * v for v in bucket))
            if norm > 0.0:
                bucket = [v / norm for v in bucket]
            vectors.append(tuple(bucket))

        validated = validate_vectors(vectors, expected_count=len(texts), expected_dimensions=dims)
        return EmbeddingBatchResult(identity=self._identity, vectors=validated)
