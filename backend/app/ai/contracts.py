"""Vendor-neutral AI provider contracts, typed DTOs, and URL safety validation."""

import ipaddress
import socket
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from urllib.parse import urlparse

from app.ai.embeddings import EmbeddingBatchResult, EmbeddingIdentity
from app.core.errors import AppError, ValidationAppError
from app.core.types import AICapability, ProviderErrorKind, ProviderHealthState, ProviderLocality

_RETRYABLE_ERROR_KINDS = frozenset(
    {
        ProviderErrorKind.UNAVAILABLE,
        ProviderErrorKind.TIMEOUT,
        ProviderErrorKind.RATE_LIMIT,
    }
)

# Platform-controlled default trusted cloud hostnames.
DEFAULT_TRUSTED_CLOUD_HOSTNAMES: frozenset[str] = frozenset({"api.openai.com"})


class ProviderError(AppError):
    """Normalized error raised by any local or cloud AI provider adapter."""

    def __init__(
        self,
        message: str,
        *,
        kind: ProviderErrorKind,
        provider_id: str,
        status_code: int = 502,
    ) -> None:
        super().__init__(message, code=f"provider_{kind.value}", status_code=status_code)
        self.kind = kind
        self.provider_id = provider_id
        self.retryable = kind in _RETRYABLE_ERROR_KINDS


def _is_prohibited_cloud_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """Return True if an IP (including IPv4-mapped IPv6) is non-public/internal."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_prohibited_cloud_ip(ip.ipv4_mapped)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_provider_base_url(
    url: str,
    *,
    allow_private_host: bool = False,
    resolve_dns: bool = False,
    allowed_hostnames: frozenset[str] | None = None,
) -> str:
    """Validate provider base URL to mitigate SSRF via untrusted endpoints.

    Note: A preflight DNS lookup reduces exposure to hostnames resolving to internal IPs
    but does not by itself eliminate DNS-rebinding/TOCTOU risks at connect time. Prefer
    platform-controlled configuration or an explicit ``allowed_hostnames`` allowlist.
    """
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValidationAppError("Provider base URL must be a valid http(s) URL.")
    if parsed.username or parsed.password:
        raise ValidationAppError("Provider base URL must not embed credentials.")
    if not allow_private_host:
        host = parsed.hostname.lower()
        if allowed_hostnames is not None and host not in {h.lower() for h in allowed_hostnames}:
            raise ValidationAppError(
                "Cloud provider hostname is not in the allowed hostnames policy."
            )
        if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
            raise ValidationAppError("Cloud provider base URL must not target local addresses.")
        is_literal_ip = False
        try:
            ip = ipaddress.ip_address(host)
            is_literal_ip = True
            if _is_prohibited_cloud_ip(ip):
                raise ValidationAppError(
                    "Cloud provider base URL must not target private/internal IP ranges."
                )
        except ValueError:
            pass

        if not is_literal_ip and resolve_dns:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            try:
                addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except socket.gaierror as exc:
                raise ValidationAppError(
                    "Cloud provider hostname could not be resolved.",
                    code="invalid_provider_host",
                ) from exc
            if not addr_infos:
                raise ValidationAppError(
                    "Cloud provider hostname resolved to no addresses.",
                    code="invalid_provider_host",
                )
            for info in addr_infos:
                raw_ip = info[4][0]
                try:
                    resolved_ip = ipaddress.ip_address(raw_ip)
                except ValueError as exc:
                    raise ValidationAppError(
                        "Cloud provider hostname resolved to an invalid IP address.",
                        code="invalid_provider_host",
                    ) from exc
                if _is_prohibited_cloud_ip(resolved_ip):
                    raise ValidationAppError(
                        "Cloud provider hostname resolves to a prohibited internal IP address.",
                        code="ssrf_blocked",
                    )
    return cleaned


@dataclass(frozen=True)
class ProviderCapabilities:
    """Explicit capability metadata declared by a provider."""

    chat: bool = False
    streaming_chat: bool = False
    embedding: bool = False
    model_discovery: bool = False

    def supports(self, capability: AICapability) -> bool:
        return bool(getattr(self, capability.value, False))

    def as_list(self) -> list[str]:
        return [cap.value for cap in AICapability if self.supports(cap)]


@dataclass(frozen=True)
class ModelDescriptor:
    """Model metadata surfaced in the central catalog (never invent unknown values)."""

    provider_id: str
    model_id: str
    display_name: str
    locality: ProviderLocality
    capabilities: frozenset[AICapability]
    available: bool = True
    discovered: bool = False
    family: str | None = None
    context_window: int | None = None
    embedding_dimensions: int | None = None
    input_cost_per_1k_tokens: float | None = None
    output_cost_per_1k_tokens: float | None = None
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderHealth:
    """Cached health observation for a provider."""

    provider_id: str
    state: ProviderHealthState
    checked_at: datetime | None = None
    last_success_at: datetime | None = None
    last_failure_at: datetime | None = None
    last_error_kind: ProviderErrorKind | None = None
    last_latency_ms: float | None = None
    detail: str = ""


@dataclass(frozen=True)
class UsageMetadata:
    """Honest token/embedding usage metadata (None when omitted by provider)."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    embedding_input_count: int | None = None


@dataclass(frozen=True)
class ChatMessage:
    """Normalized chat message."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class ChatRequest:
    """Vendor-neutral chat completion request."""

    model: str
    messages: tuple[ChatMessage, ...]
    temperature: float = 0.2
    max_tokens: int | None = None
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class ChatResponse:
    """Vendor-neutral chat completion response."""

    provider_id: str
    model: str
    content: str
    finish_reason: str | None
    usage: UsageMetadata
    latency_ms: float


class AIProvider(Protocol):
    """Base contract for all registered AI providers."""

    provider_id: str
    display_name: str
    locality: ProviderLocality
    capabilities: ProviderCapabilities

    @property
    def configured(self) -> bool: ...

    def health_check(self) -> ProviderHealth: ...

    def discover_models(self) -> list[ModelDescriptor]: ...


class ChatProvider(AIProvider, Protocol):
    """Optional capability protocol for chat completion."""

    def chat(self, request: ChatRequest) -> ChatResponse: ...


class EmbeddingCapableProvider(AIProvider, Protocol):
    """Optional capability protocol for batch text embeddings."""

    def embed(self, texts: list[str], *, model: str, dimensions: int) -> EmbeddingBatchResult: ...

    def embedding_identity(self, *, model: str, dimensions: int) -> EmbeddingIdentity: ...
