"""Independent OpenAI-compatible cloud AI provider adapter.

Disabled honestly when no API key is configured. Never logs API keys, auth headers,
or raw prompts. Never makes paid calls during normal CI (tested with HTTP mocks).
"""

import time
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from app.ai.contracts import (
    DEFAULT_TRUSTED_CLOUD_HOSTNAMES,
    ChatRequest,
    ChatResponse,
    ModelDescriptor,
    ProviderCapabilities,
    ProviderError,
    ProviderHealth,
    UsageMetadata,
    validate_provider_base_url,
)
from app.ai.embeddings import EmbeddingBatchResult, EmbeddingIdentity, validate_vectors
from app.core.errors import ValidationAppError
from app.core.types import AICapability, ProviderErrorKind, ProviderHealthState, ProviderLocality


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _classify_http_status(status_code: int) -> ProviderErrorKind:
    if status_code in {401, 403}:
        return ProviderErrorKind.AUTH_FAILURE
    if status_code == 404:
        return ProviderErrorKind.MODEL_NOT_FOUND
    if status_code == 429:
        return ProviderErrorKind.RATE_LIMIT
    if status_code == 400:
        return ProviderErrorKind.INVALID_REQUEST
    return ProviderErrorKind.UNAVAILABLE


class OpenAICompatibleProvider:
    """Cloud adapter targeting OpenAI-compatible chat, embedding, and models APIs."""

    locality = ProviderLocality.CLOUD
    capabilities = ProviderCapabilities(
        chat=True,
        streaming_chat=False,
        embedding=True,
        model_discovery=True,
    )

    def __init__(
        self,
        *,
        provider_id: str = "openai",
        display_name: str = "OpenAI-Compatible (Cloud)",
        base_url: str = "https://api.openai.com",
        api_key: str = "",
        default_chat_model: str = "gpt-4o-mini",
        default_embedding_model: str = "text-embedding-3-small",
        default_embedding_dimensions: int = 1536,
        timeout_seconds: float = 30.0,
        allow_private_host: bool = False,
        resolve_dns: bool | None = None,
        allowed_hostnames: frozenset[str] | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.display_name = display_name
        # Enforce platform-controlled allowlist and DNS checks by default for cloud hosts.
        effective_allowlist = (
            allowed_hostnames
            if allowed_hostnames is not None
            else (None if allow_private_host else DEFAULT_TRUSTED_CLOUD_HOSTNAMES)
        )
        effective_resolve_dns = resolve_dns if resolve_dns is not None else (not allow_private_host)
        # Exact scheme+hostname match (never prefix match) for offline built-in default.
        parsed_url = urlparse(base_url.strip())
        is_exact_builtin_openai = (
            parsed_url.scheme == "https"
            and (parsed_url.hostname or "").lower() == "api.openai.com"
            and parsed_url.username is None
            and parsed_url.password is None
        )
        if (
            resolve_dns is None
            and not allow_private_host
            and effective_allowlist == DEFAULT_TRUSTED_CLOUD_HOSTNAMES
            and is_exact_builtin_openai
        ):
            effective_resolve_dns = False
        self._base_url = validate_provider_base_url(
            base_url,
            allow_private_host=allow_private_host,
            resolve_dns=effective_resolve_dns,
            allowed_hostnames=effective_allowlist,
        )
        self._api_key = api_key.strip()
        self._default_chat_model = default_chat_model
        self._default_embedding_model = default_embedding_model
        self._default_embedding_dimensions = default_embedding_dimensions
        self._timeout = timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise ProviderError(
                f"Cloud provider '{self.provider_id}' is not configured (missing API key).",
                kind=ProviderErrorKind.AUTH_FAILURE,
                provider_id=self.provider_id,
                status_code=503,
            )
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    def health_check(self) -> ProviderHealth:
        now = _utc_now()
        if not self.configured:
            return ProviderHealth(
                provider_id=self.provider_id,
                state=ProviderHealthState.UNHEALTHY,
                checked_at=now,
                last_failure_at=now,
                last_error_kind=ProviderErrorKind.AUTH_FAILURE,
                detail="API key not configured.",
            )
        start = time.perf_counter()
        try:
            with httpx.Client(timeout=min(self._timeout, 5.0), follow_redirects=False) as client:
                resp = client.get(f"{self._base_url}/v1/models", headers=self._headers())
            latency = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code == 200:
                return ProviderHealth(
                    provider_id=self.provider_id,
                    state=ProviderHealthState.HEALTHY,
                    checked_at=now,
                    last_success_at=now,
                    last_latency_ms=latency,
                    detail="Provider reachable.",
                )
            return ProviderHealth(
                provider_id=self.provider_id,
                state=ProviderHealthState.UNHEALTHY,
                checked_at=now,
                last_failure_at=now,
                last_error_kind=_classify_http_status(resp.status_code),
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
        headers = self._headers()
        try:
            with httpx.Client(timeout=min(self._timeout, 10.0), follow_redirects=False) as client:
                resp = client.get(f"{self._base_url}/v1/models", headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "Cloud model discovery timed out.",
                kind=ProviderErrorKind.TIMEOUT,
                provider_id=self.provider_id,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Cloud provider unreachable: {type(exc).__name__}.",
                kind=ProviderErrorKind.UNAVAILABLE,
                provider_id=self.provider_id,
            ) from exc

        if resp.status_code != 200:
            raise ProviderError(
                f"Cloud model discovery failed with HTTP {resp.status_code}.",
                kind=_classify_http_status(resp.status_code),
                provider_id=self.provider_id,
            )

        raw = resp.json().get("data")
        if not isinstance(raw, list):
            raise ProviderError(
                "Malformed /v1/models response.",
                kind=ProviderErrorKind.INVALID_RESPONSE,
                provider_id=self.provider_id,
            )
        models: list[ModelDescriptor] = []
        for entry in raw:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            model_id = entry["id"]
            caps = (
                frozenset({AICapability.EMBEDDING})
                if model_id == self._default_embedding_model
                else frozenset({AICapability.CHAT})
            )
            models.append(
                ModelDescriptor(
                    provider_id=self.provider_id,
                    model_id=model_id,
                    display_name=model_id,
                    locality=self.locality,
                    capabilities=caps,
                    available=True,
                    discovered=True,
                    embedding_dimensions=(
                        self._default_embedding_dimensions
                        if AICapability.EMBEDDING in caps
                        else None
                    ),
                )
            )
        return models

    def chat(self, request: ChatRequest) -> ChatResponse:
        headers = self._headers()
        timeout = request.timeout_seconds or self._timeout
        payload: dict[str, object] = {
            "model": request.model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens

        start = time.perf_counter()
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                resp = client.post(
                    f"{self._base_url}/v1/chat/completions", headers=headers, json=payload
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "Cloud chat request timed out.",
                kind=ProviderErrorKind.TIMEOUT,
                provider_id=self.provider_id,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Cloud chat connection failed: {type(exc).__name__}.",
                kind=ProviderErrorKind.UNAVAILABLE,
                provider_id=self.provider_id,
            ) from exc

        latency = round((time.perf_counter() - start) * 1000, 2)
        if resp.status_code != 200:
            raise ProviderError(
                f"Cloud chat failed with HTTP {resp.status_code}.",
                kind=_classify_http_status(resp.status_code),
                provider_id=self.provider_id,
            )

        data = resp.json()
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError(
                "Cloud chat response missing choices.",
                kind=ProviderErrorKind.INVALID_RESPONSE,
                provider_id=self.provider_id,
            )
        first = choices[0]
        msg = first.get("message") if isinstance(first, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str):
            raise ProviderError(
                "Malformed cloud chat message content.",
                kind=ProviderErrorKind.INVALID_RESPONSE,
                provider_id=self.provider_id,
            )

        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        in_tok = (
            int(raw_usage["prompt_tokens"])
            if isinstance(raw_usage.get("prompt_tokens"), int)
            else None
        )
        out_tok = (
            int(raw_usage["completion_tokens"])
            if isinstance(raw_usage.get("completion_tokens"), int)
            else None
        )
        tot_tok = (
            int(raw_usage["total_tokens"])
            if isinstance(raw_usage.get("total_tokens"), int)
            else None
        )

        return ChatResponse(
            provider_id=self.provider_id,
            model=str(data.get("model") or request.model),
            content=content,
            finish_reason=(
                first.get("finish_reason") if isinstance(first.get("finish_reason"), str) else None
            ),
            usage=UsageMetadata(
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
            ),
            latency_ms=latency,
        )

    def embedding_identity(self, *, model: str, dimensions: int) -> EmbeddingIdentity:
        return EmbeddingIdentity(provider=self.provider_id, model=model, dimensions=dimensions)

    def embed(self, texts: list[str], *, model: str, dimensions: int) -> EmbeddingBatchResult:
        headers = self._headers()
        if not texts:
            return EmbeddingBatchResult(
                identity=self.embedding_identity(model=model, dimensions=dimensions),
                vectors=(),
            )
        try:
            with httpx.Client(timeout=self._timeout, follow_redirects=False) as client:
                resp = client.post(
                    f"{self._base_url}/v1/embeddings",
                    headers=headers,
                    json={"model": model, "input": texts},
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "Cloud embedding request timed out.",
                kind=ProviderErrorKind.TIMEOUT,
                provider_id=self.provider_id,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Cloud embedding connection failed: {type(exc).__name__}.",
                kind=ProviderErrorKind.UNAVAILABLE,
                provider_id=self.provider_id,
            ) from exc

        if resp.status_code != 200:
            raise ProviderError(
                f"Cloud embedding failed with HTTP {resp.status_code}.",
                kind=_classify_http_status(resp.status_code),
                provider_id=self.provider_id,
            )

        payload = resp.json()
        data = payload.get("data")
        if not isinstance(data, list):
            raise ProviderError(
                "Malformed /v1/embeddings response.",
                kind=ProviderErrorKind.INVALID_RESPONSE,
                provider_id=self.provider_id,
            )

        reported_model_raw = payload.get("model")
        if isinstance(reported_model_raw, str) and reported_model_raw.strip():
            reported_model = reported_model_raw.strip()
            if reported_model != model.strip():
                raise ProviderError(
                    f"Cloud provider reported mismatched embedding model '{reported_model}' "
                    f"(expected '{model}').",
                    kind=ProviderErrorKind.INVALID_RESPONSE,
                    provider_id=self.provider_id,
                )
            identity = EmbeddingIdentity(
                provider=self.provider_id,
                model=model,
                dimensions=dimensions,
                identity_verified=True,
                identity_source="provider_response",
                reported_model=reported_model,
            )
        else:
            identity = EmbeddingIdentity(
                provider=self.provider_id,
                model=model,
                dimensions=dimensions,
                identity_verified=False,
                identity_source="request_declared",
                reported_model=None,
            )

        sorted_items = sorted(data, key=lambda item: int(item.get("index", 0)))
        raw_vecs = [item["embedding"] for item in sorted_items if isinstance(item, dict)]
        try:
            validated = validate_vectors(
                raw_vecs, expected_count=len(texts), expected_dimensions=dimensions
            )
        except ValidationAppError as exc:
            raise ProviderError(
                exc.message,
                kind=ProviderErrorKind.INVALID_RESPONSE,
                provider_id=self.provider_id,
            ) from exc
        return EmbeddingBatchResult(identity=identity, vectors=validated)
