"""Central AI provider registry, cached health monitoring, and model catalog."""

import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.ai.contracts import AIProvider, ModelDescriptor, ProviderHealth
from app.core.types import AICapability, ProviderErrorKind, ProviderHealthState


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class _RegisteredProvider:
    provider: AIProvider
    enabled: bool = True
    configured_models: list[ModelDescriptor] = field(default_factory=list)
    health: ProviderHealth | None = None
    health_checked_monotonic: float = 0.0


class ProviderRegistry:
    """Thread-safe registry managing providers, capability lookups, and cached health."""

    def __init__(self, *, health_ttl_seconds: int = 60) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, _RegisteredProvider] = {}
        self._health_ttl = max(5, health_ttl_seconds)

    def register(
        self,
        provider: AIProvider,
        *,
        enabled: bool = True,
        configured_models: list[ModelDescriptor] | None = None,
    ) -> None:
        with self._lock:
            self._entries[provider.provider_id] = _RegisteredProvider(
                provider=provider,
                enabled=enabled,
                configured_models=list(configured_models or ()),
                health=ProviderHealth(
                    provider_id=provider.provider_id,
                    state=ProviderHealthState.UNKNOWN,
                ),
            )

    def get(self, provider_id: str) -> AIProvider | None:
        with self._lock:
            entry = self._entries.get(provider_id)
            return entry.provider if entry is not None else None

    def is_enabled(self, provider_id: str) -> bool:
        with self._lock:
            entry = self._entries.get(provider_id)
            return bool(entry is not None and entry.enabled and entry.provider.configured)

    def set_enabled(self, provider_id: str, enabled: bool) -> bool:
        with self._lock:
            entry = self._entries.get(provider_id)
            if entry is None:
                return False
            entry.enabled = enabled
            return True

    def list_providers(self) -> list[dict[str, object]]:
        with self._lock:
            result: list[dict[str, object]] = []
            for entry in self._entries.values():
                p = entry.provider
                health = entry.health or ProviderHealth(
                    provider_id=p.provider_id, state=ProviderHealthState.UNKNOWN
                )
                result.append(
                    {
                        "provider_id": p.provider_id,
                        "display_name": p.display_name,
                        "locality": p.locality.value,
                        "configured": p.configured,
                        "enabled": entry.enabled,
                        "capabilities": p.capabilities.as_list(),
                        "health_state": health.state.value,
                        "last_latency_ms": health.last_latency_ms,
                        "last_error_kind": (
                            health.last_error_kind.value if health.last_error_kind else None
                        ),
                        "detail": health.detail,
                    }
                )
            return result

    def get_health(self, provider_id: str, *, force_refresh: bool = False) -> ProviderHealth:
        with self._lock:
            entry = self._entries.get(provider_id)
            if entry is None:
                return ProviderHealth(
                    provider_id=provider_id,
                    state=ProviderHealthState.UNHEALTHY,
                    last_error_kind=ProviderErrorKind.UNAVAILABLE,
                    detail="Provider not registered.",
                )
            age = time.monotonic() - entry.health_checked_monotonic
            if not force_refresh and entry.health is not None and age < self._health_ttl:
                return entry.health
            provider = entry.provider

        observed = provider.health_check()
        with self._lock:
            if provider_id in self._entries:
                self._entries[provider_id].health = observed
                self._entries[provider_id].health_checked_monotonic = time.monotonic()
        return observed

    def record_success(self, provider_id: str, *, latency_ms: float) -> None:
        now = _utc_now()
        with self._lock:
            entry = self._entries.get(provider_id)
            if entry is not None:
                entry.health = ProviderHealth(
                    provider_id=provider_id,
                    state=ProviderHealthState.HEALTHY,
                    checked_at=now,
                    last_success_at=now,
                    last_latency_ms=latency_ms,
                    detail="Recent request succeeded.",
                )
                entry.health_checked_monotonic = time.monotonic()

    def record_failure(self, provider_id: str, *, error_kind: ProviderErrorKind) -> None:
        now = _utc_now()
        state = (
            ProviderHealthState.DEGRADED
            if error_kind == ProviderErrorKind.RATE_LIMIT
            else ProviderHealthState.UNHEALTHY
        )
        with self._lock:
            entry = self._entries.get(provider_id)
            if entry is not None:
                entry.health = ProviderHealth(
                    provider_id=provider_id,
                    state=state,
                    checked_at=now,
                    last_failure_at=now,
                    last_error_kind=error_kind,
                    detail=f"Last failure: {error_kind.value}.",
                )
                entry.health_checked_monotonic = time.monotonic()

    def list_models(
        self,
        *,
        provider_id: str | None = None,
        capability: AICapability | None = None,
    ) -> list[ModelDescriptor]:
        with self._lock:
            entries = (
                [self._entries[provider_id]]
                if provider_id and provider_id in self._entries
                else list(self._entries.values())
            )
            models: list[ModelDescriptor] = []
            for entry in entries:
                for model in entry.configured_models:
                    if capability is None or capability in model.capabilities:
                        models.append(model)
            return models

    def get_model(self, provider_id: str, model_id: str) -> ModelDescriptor | None:
        """Return model metadata strictly scoped to ``provider_id``."""
        with self._lock:
            entry = self._entries.get(provider_id)
            if entry is None:
                return None
            for model in entry.configured_models:
                if model.model_id == model_id and model.provider_id == provider_id:
                    return model
            return None

    def discover_provider_models(self, provider_id: str) -> list[ModelDescriptor]:
        with self._lock:
            entry = self._entries.get(provider_id)
            if entry is None:
                return []
            provider = entry.provider
        if not provider.configured or not provider.capabilities.model_discovery:
            return []
        discovered = provider.discover_models()
        with self._lock:
            if provider_id in self._entries:
                existing = {m.model_id: m for m in self._entries[provider_id].configured_models}
                for model in discovered:
                    existing[model.model_id] = model
                self._entries[provider_id].configured_models = list(existing.values())
        return discovered
