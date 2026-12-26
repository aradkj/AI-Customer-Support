"""Ollama local AI provider adapter (chat, embeddings, discovery, health).

Reuses the Phase 2 ``OllamaEmbeddingProvider`` rather than duplicating embedding logic.
Never logs raw prompts or document content.
"""

import time
from datetime import UTC, datetime

import httpx

from app.ai.contracts import (
    ChatRequest,
    ChatResponse,
    ModelDescriptor,
    ProviderCapabilities,
    ProviderError,
    ProviderHealth,
    UsageMetadata,
    validate_provider_base_url,
)
from app.ai.embeddings import EmbeddingBatchResult, EmbeddingIdentity, OllamaEmbeddingProvider
from app.core.errors import ExternalServiceError, ValidationAppError
from app.core.types import AICapability, ProviderErrorKind, ProviderHealthState, ProviderLocality


def _utc_now() -> datetime:
    return datetime.now(UTC)


class OllamaProvider:
    """Local inference adapter for Ollama servers."""

    provider_id = "ollama"
    display_name = "Ollama (Local)"
    locality = ProviderLocality.LOCAL
    capabilities = ProviderCapabilities(
        chat=True,
        streaming_chat=False,
        embedding=True,
        model_discovery=True,
    )

    def __init__(
        self,
        *,
        base_url: str,
        default_chat_model: str,
        default_embedding_model: str,
        default_embedding_dimensions: int,
        timeout_seconds: float = 30.0,
    ) -> None:
        # Local Ollama is explicitly permitted to target localhost / private docker hosts.
        self._base_url = validate_provider_base_url(base_url, allow_private_host=True)
        self._default_chat_model = default_chat_model
        self._default_embedding_model = default_embedding_model
        self._default_embedding_dimensions = default_embedding_dimensions
        self._timeout = timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self._base_url)

    def health_check(self) -> ProviderHealth:
        start = time.perf_counter()
        now = _utc_now()
        try:
            with httpx.Client(timeout=min(self._timeout, 5.0)) as client:
                resp = client.get(f"{self._base_url}/api/tags")
            latency = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code == 200:
                return ProviderHealth(
                    provider_id=self.provider_id,
                    state=ProviderHealthState.HEALTHY,
                    checked_at=now,
                    last_success_at=now,
                    last_latency_ms=latency,
                    detail="Ollama reachable.",
                )
            return ProviderHealth(
                provider_id=self.provider_id,
                state=ProviderHealthState.UNHEALTHY,
                checked_at=now,
                last_failure_at=now,
                last_error_kind=ProviderErrorKind.UNAVAILABLE,
                last_latency_ms=latency,
                detail=f"HTTP {resp.status_code}",
            )
        except httpx.TimeoutException:
            return ProviderHealth(
                provider_id=self.provider_id,
                state=ProviderHealthState.UNHEALTHY,
                checked_at=now,
                last_failure_at=now,
                last_error_kind=ProviderErrorKind.TIMEOUT,
                detail="Health check timed out.",
            )
        except httpx.HTTPError as exc:
            return ProviderHealth(
                provider_id=self.provider_id,
                state=ProviderHealthState.UNHEALTHY,
                checked_at=now,
                last_failure_at=now,
                last_error_kind=ProviderErrorKind.UNAVAILABLE,
                detail=type(exc).__name__,
            )

    def discover_models(self) -> list[ModelDescriptor]:
        try:
            with httpx.Client(timeout=min(self._timeout, 10.0)) as client:
                resp = client.get(f"{self._base_url}/api/tags")
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "Ollama model discovery timed out.",
                kind=ProviderErrorKind.TIMEOUT,
                provider_id=self.provider_id,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Ollama unreachable: {type(exc).__name__}.",
                kind=ProviderErrorKind.UNAVAILABLE,
                provider_id=self.provider_id,
            ) from exc

        if resp.status_code != 200:
            raise ProviderError(
                f"Ollama returned HTTP {resp.status_code} during model discovery.",
                kind=ProviderErrorKind.UNAVAILABLE,
                provider_id=self.provider_id,
            )

        data = resp.json()
        raw_models = data.get("models")
        if not isinstance(raw_models, list):
            raise ProviderError(
                "Malformed Ollama /api/tags response.",
                kind=ProviderErrorKind.INVALID_RESPONSE,
                provider_id=self.provider_id,
            )

        catalog: list[ModelDescriptor] = []
        for entry in raw_models:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                continue
            name = entry["name"]
            details = entry.get("details") if isinstance(entry.get("details"), dict) else {}
            family = details.get("family") if isinstance(details.get("family"), str) else None
            # Declare capabilities explicitly from Ollama metadata / config rather than guessing.
            caps: set[AICapability] = {AICapability.CHAT}
            if name == self._default_embedding_model or name.startswith(
                f"{self._default_embedding_model}:"
            ):
                caps = {AICapability.EMBEDDING}
            catalog.append(
                ModelDescriptor(
                    provider_id=self.provider_id,
                    model_id=name,
                    display_name=name,
                    locality=self.locality,
                    capabilities=frozenset(caps),
                    available=True,
                    discovered=True,
                    family=family,
                    context_window=None,
                    embedding_dimensions=(
                        self._default_embedding_dimensions
                        if AICapability.EMBEDDING in caps
                        else None
                    ),
                    input_cost_per_1k_tokens=0.0,
                    output_cost_per_1k_tokens=0.0,
                )
            )
        return catalog

    def chat(self, request: ChatRequest) -> ChatResponse:
        start = time.perf_counter()
        timeout = request.timeout_seconds or self._timeout
        payload: dict[str, object] = {
            "model": request.model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "stream": False,
            "options": {"temperature": request.temperature},
        }
        if request.max_tokens is not None:
            payload["options"] = {
                "temperature": request.temperature,
                "num_predict": request.max_tokens,
            }

        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(f"{self._base_url}/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "Ollama chat request timed out.",
                kind=ProviderErrorKind.TIMEOUT,
                provider_id=self.provider_id,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Ollama chat connection failed: {type(exc).__name__}.",
                kind=ProviderErrorKind.UNAVAILABLE,
                provider_id=self.provider_id,
            ) from exc

        latency = round((time.perf_counter() - start) * 1000, 2)
        if resp.status_code == 404:
            raise ProviderError(
                f"Ollama model '{request.model}' not found.",
                kind=ProviderErrorKind.MODEL_NOT_FOUND,
                provider_id=self.provider_id,
                status_code=404,
            )
        if resp.status_code != 200:
            raise ProviderError(
                f"Ollama chat failed with HTTP {resp.status_code}.",
                kind=ProviderErrorKind.UNAVAILABLE,
                provider_id=self.provider_id,
            )

        data = resp.json()
        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ProviderError(
                "Malformed Ollama /api/chat response.",
                kind=ProviderErrorKind.INVALID_RESPONSE,
                provider_id=self.provider_id,
            )

        prompt_eval = data.get("prompt_eval_count")
        eval_count = data.get("eval_count")
        in_tok = int(prompt_eval) if isinstance(prompt_eval, int) else None
        out_tok = int(eval_count) if isinstance(eval_count, int) else None
        total_tok = (in_tok + out_tok) if (in_tok is not None and out_tok is not None) else None

        return ChatResponse(
            provider_id=self.provider_id,
            model=str(data.get("model") or request.model),
            content=content,
            finish_reason=data.get("done_reason")
            if isinstance(data.get("done_reason"), str)
            else None,
            usage=UsageMetadata(
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=total_tok,
            ),
            latency_ms=latency,
        )

    def embedding_identity(self, *, model: str, dimensions: int) -> EmbeddingIdentity:
        return EmbeddingIdentity(provider=self.provider_id, model=model, dimensions=dimensions)

    def embed(self, texts: list[str], *, model: str, dimensions: int) -> EmbeddingBatchResult:
        adapter = OllamaEmbeddingProvider(
            base_url=self._base_url,
            model=model,
            dimensions=dimensions,
            timeout_seconds=self._timeout,
        )
        try:
            return adapter.embed_texts(texts)
        except ValidationAppError as exc:
            raise ProviderError(
                exc.message,
                kind=ProviderErrorKind.INVALID_RESPONSE,
                provider_id=self.provider_id,
            ) from exc
        except ExternalServiceError as exc:
            raise ProviderError(
                exc.message,
                kind=ProviderErrorKind.UNAVAILABLE,
                provider_id=self.provider_id,
            ) from exc
