"""Privacy-enforced intelligent AI model router with bounded retries and usage tracking.

CRITICAL INVARIANT: Every candidate (primary AND every fallback) is evaluated against
the organization's DataTransferPolicy and DataClassification before any call is made.
Missing/uncertain classification fails closed for cloud transfer.
"""

import random
import time
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.contracts import ChatRequest, ChatResponse, ProviderError, UsageMetadata
from app.core.logging import request_id_ctx
from app.core.tenant import apply_db_tenant_context
from app.core.types import (
    AICapability,
    DataCategory,
    DataClassification,
    DataTransferPolicy,
    ProviderErrorKind,
    ProviderHealthState,
    ProviderLocality,
)
from app.modules.organizations.models import Organization
from app.modules.organizations.policy import DataTransferPolicyEvaluator, parse_policy_config
from app.modules.providers.models import AIUsageEvent, OrganizationAIConfig
from app.modules.providers.registry import ProviderRegistry

# Maps sensitivity classification to cloud eligibility under HYBRID_WITH_DATA_RESTRICTIONS.
_CLASSIFICATION_CATEGORIES: dict[DataClassification, frozenset[DataCategory]] = {
    DataClassification.PUBLIC: frozenset(),
    DataClassification.INTERNAL: frozenset({DataCategory.GENERAL}),
    DataClassification.CONFIDENTIAL: frozenset({DataCategory.PII, DataCategory.FINANCIAL}),
    DataClassification.RESTRICTED: frozenset(
        {DataCategory.PII, DataCategory.FINANCIAL, DataCategory.HEALTH, DataCategory.CREDENTIALS}
    ),
}


@dataclass(frozen=True)
class CandidateRef:
    provider_id: str
    model_id: str
    locality: ProviderLocality


@dataclass(frozen=True)
class RejectedCandidate:
    provider_id: str
    model_id: str
    reason: str


@dataclass(frozen=True)
class RoutingDecision:
    """Deterministic, explainable routing decision (never contains prompts or secrets)."""

    decision_id: str
    capability: AICapability
    selected: CandidateRef | None
    fallback_chain: tuple[CandidateRef, ...]
    cloud_permitted: bool
    policy_name: str | None
    policy_reason: str
    classification: str | None
    rejected_candidates: tuple[RejectedCandidate, ...] = field(default_factory=tuple)


def evaluate_cloud_transfer(
    *,
    organization: Organization,
    classification: DataClassification | None,
    data_categories: frozenset[DataCategory] | None = None,
    evaluator: DataTransferPolicyEvaluator | None = None,
) -> tuple[bool, str]:
    """Fail-closed gate determining whether cloud providers may receive content."""
    ev = evaluator or DataTransferPolicyEvaluator()
    cfg = parse_policy_config(organization.data_transfer_policy, organization.settings_json)
    if cfg is None:
        return False, "Missing or invalid data-transfer policy; failing closed."

    if cfg.policy == DataTransferPolicy.LOCAL_ONLY:
        return False, "Organization policy LOCAL_ONLY prohibits external cloud transmission."

    # Missing/uncertain classification fails closed for HYBRID_WITH_DATA_RESTRICTIONS.
    if cfg.policy == DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS:
        if classification is None:
            return (
                False,
                "Missing data classification under HYBRID_WITH_DATA_RESTRICTIONS; failing closed.",
            )
        if classification in {DataClassification.CONFIDENTIAL, DataClassification.RESTRICTED}:
            return (
                False,
                f"Classification '{classification.value}' prohibits unredacted cloud transmission.",
            )

    categories = data_categories
    if categories is None:
        categories = (
            _CLASSIFICATION_CATEGORIES.get(classification, frozenset({DataCategory.PII}))
            if classification is not None
            else frozenset({DataCategory.PII})
        )
    decision = ev.evaluate(cfg, data_categories=categories)
    return decision.allow_cloud, decision.reason


def get_or_default_ai_config(
    session: Session,
    *,
    organization_id: str,
    default_local_model: str = "llama3.2",
    default_embedding_model: str = "nomic-embed-text",
    default_embedding_dimensions: int = 768,
) -> OrganizationAIConfig:
    """Return stored org AI config or a safe local-only default object (unsaved)."""
    existing = session.execute(
        select(OrganizationAIConfig).where(OrganizationAIConfig.organization_id == organization_id)
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    return OrganizationAIConfig(
        organization_id=organization_id,
        preferred_chat_provider="ollama",
        preferred_chat_model=default_local_model,
        preferred_embedding_provider="ollama",
        preferred_embedding_model=default_embedding_model,
        preferred_embedding_dimensions=default_embedding_dimensions,
        allowed_providers_json=["ollama"],
        allowed_models_json=[],
        prefer_local=True,
        fallback_enabled=False,
    )


class ModelRouterService:
    """Routes chat/embedding requests with strict privacy gating, retries, and usage logging."""

    def __init__(
        self,
        *,
        registry: ProviderRegistry,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.05,
        pricing_table: dict[tuple[str, str], tuple[float, float]] | None = None,
    ) -> None:
        self._registry = registry
        self._max_retries = max(0, max_retries)
        self._base_backoff = max(0.0, base_backoff_seconds)
        # Map (provider_id, model_id) -> (input_usd_per_1k, output_usd_per_1k)
        self._pricing = pricing_table or {}

    def route(
        self,
        *,
        organization: Organization,
        config: OrganizationAIConfig,
        capability: AICapability,
        classification: DataClassification | None = None,
        data_categories: frozenset[DataCategory] | None = None,
    ) -> RoutingDecision:
        """Compute a deterministic, explainable routing plan without calling providers."""
        decision_id = str(uuid.uuid4())
        cloud_ok, policy_reason = evaluate_cloud_transfer(
            organization=organization,
            classification=classification,
            data_categories=data_categories,
        )

        allowed_providers = set(config.allowed_providers_json or ())
        allowed_models = set(config.allowed_models_json or ())

        preferred_provider = (
            config.preferred_embedding_provider
            if capability == AICapability.EMBEDDING
            else config.preferred_chat_provider
        )
        preferred_model = (
            config.preferred_embedding_model
            if capability == AICapability.EMBEDDING
            else config.preferred_chat_model
        )

        raw_candidates: list[tuple[str, str]] = [(preferred_provider, preferred_model)]
        if config.fallback_enabled:
            for model in self._registry.list_models(capability=capability):
                pair = (model.provider_id, model.model_id)
                if pair not in raw_candidates:
                    raw_candidates.append(pair)

        # Deterministic ordering: preferred first, then locality preference, then provider/model.
        def sort_key(pair: tuple[str, str]) -> tuple[int, int, str, str]:
            is_pref = 0 if pair == (preferred_provider, preferred_model) else 1
            prov = self._registry.get(pair[0])
            if prov is None:
                loc_rank = 2
            elif config.prefer_local:
                loc_rank = 0 if prov.locality == ProviderLocality.LOCAL else 1
            else:
                loc_rank = 0 if prov.locality == ProviderLocality.CLOUD else 1
            return (is_pref, loc_rank, pair[0], pair[1])

        ordered = sorted(raw_candidates, key=sort_key)

        eligible: list[CandidateRef] = []
        rejected: list[RejectedCandidate] = []
        for provider_id, model_id in ordered:
            provider = self._registry.get(provider_id)
            if provider is None:
                rejected.append(RejectedCandidate(provider_id, model_id, "provider_not_registered"))
                continue
            if not self._registry.is_enabled(provider_id):
                rejected.append(
                    RejectedCandidate(provider_id, model_id, "provider_disabled_or_unconfigured")
                )
                continue
            if not provider.capabilities.supports(capability):
                rejected.append(RejectedCandidate(provider_id, model_id, "capability_unsupported"))
                continue
            if provider_id not in allowed_providers:
                rejected.append(
                    RejectedCandidate(provider_id, model_id, "provider_not_allowed_for_org")
                )
                continue
            if allowed_models and model_id not in allowed_models:
                rejected.append(
                    RejectedCandidate(provider_id, model_id, "model_not_allowed_for_org")
                )
                continue
            if provider.locality == ProviderLocality.CLOUD and not cloud_ok:
                rejected.append(
                    RejectedCandidate(provider_id, model_id, f"policy_rejected: {policy_reason}")
                )
                continue
            health = self._registry.get_health(provider_id, force_refresh=False)
            if health.state == ProviderHealthState.UNHEALTHY:
                rejected.append(RejectedCandidate(provider_id, model_id, "provider_unhealthy"))
                continue
            eligible.append(CandidateRef(provider_id, model_id, provider.locality))

        selected = eligible[0] if eligible else None
        fallbacks = tuple(eligible[1:]) if len(eligible) > 1 else ()
        return RoutingDecision(
            decision_id=decision_id,
            capability=capability,
            selected=selected,
            fallback_chain=fallbacks,
            cloud_permitted=cloud_ok,
            policy_name=organization.data_transfer_policy,
            policy_reason=policy_reason,
            classification=classification.value if classification else None,
            rejected_candidates=tuple(rejected),
        )

    def _estimate_cost(
        self, *, provider_id: str, model_id: str, usage: UsageMetadata
    ) -> float | None:
        rates = self._pricing.get((provider_id, model_id))
        if rates is None or usage.input_tokens is None or usage.output_tokens is None:
            return None
        in_rate, out_rate = rates
        return round(
            (usage.input_tokens / 1000.0) * in_rate + (usage.output_tokens / 1000.0) * out_rate,
            8,
        )

    def _record_usage(
        self,
        session: Session,
        *,
        organization_id: str,
        candidate: CandidateRef,
        capability: AICapability,
        decision_id: str,
        usage: UsageMetadata,
        latency_ms: float,
        retry_count: int,
        fallback_count: int,
        success: bool,
        error_kind: ProviderErrorKind | None = None,
    ) -> None:
        apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
        event = AIUsageEvent(
            organization_id=organization_id,
            provider_id=candidate.provider_id,
            model_id=candidate.model_id,
            capability=capability.value,
            locality=candidate.locality.value,
            request_id=request_id_ctx.get(),
            routing_decision_id=decision_id,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            total_tokens=usage.total_tokens,
            embedding_input_count=usage.embedding_input_count,
            latency_ms=latency_ms,
            retry_count=retry_count,
            fallback_count=fallback_count,
            success=success,
            error_kind=error_kind.value if error_kind else None,
            estimated_cost_usd=(
                self._estimate_cost(
                    provider_id=candidate.provider_id,
                    model_id=candidate.model_id,
                    usage=usage,
                )
                if success
                else None
            ),
        )
        session.add(event)
        session.flush()
        session.commit()

    def execute_chat(
        self,
        session: Session,
        *,
        organization: Organization,
        config: OrganizationAIConfig,
        request: ChatRequest,
        classification: DataClassification | None = None,
        data_categories: frozenset[DataCategory] | None = None,
    ) -> tuple[ChatResponse, RoutingDecision]:
        """Execute a routed chat completion with bounded retries and privacy-safe fallback."""
        org_id = organization.id
        decision = self.route(
            organization=organization,
            config=config,
            capability=AICapability.CHAT,
            classification=classification,
            data_categories=data_categories,
        )
        if decision.selected is None:
            raise ProviderError(
                f"No eligible chat provider available ({decision.policy_reason}).",
                kind=(
                    ProviderErrorKind.POLICY_REJECTED
                    if not decision.cloud_permitted
                    else ProviderErrorKind.UNAVAILABLE
                ),
                provider_id="router",
                status_code=403 if not decision.cloud_permitted else 503,
            )

        chain = [decision.selected, *decision.fallback_chain]
        last_error: ProviderError | None = None

        for fallback_idx, candidate in enumerate(chain):
            provider = self._registry.get(candidate.provider_id)
            if provider is None:
                continue

            # Defense-in-depth: re-verify privacy gate right before EVERY dispatch.
            if candidate.locality == ProviderLocality.CLOUD:
                cloud_ok, reason = evaluate_cloud_transfer(
                    organization=organization,
                    classification=classification,
                    data_categories=data_categories,
                )
                if not cloud_ok:
                    raise ProviderError(
                        f"Blocked cloud dispatch: {reason}",
                        kind=ProviderErrorKind.POLICY_REJECTED,
                        provider_id=candidate.provider_id,
                        status_code=403,
                    )

            for attempt in range(self._max_retries + 1):
                try:
                    req = ChatRequest(
                        model=candidate.model_id,
                        messages=request.messages,
                        temperature=request.temperature,
                        max_tokens=request.max_tokens,
                        timeout_seconds=request.timeout_seconds,
                    )
                    response = provider.chat(req)  # type: ignore[attr-defined]
                    self._registry.record_success(
                        candidate.provider_id, latency_ms=response.latency_ms
                    )
                    self._record_usage(
                        session,
                        organization_id=org_id,
                        candidate=candidate,
                        capability=AICapability.CHAT,
                        decision_id=decision.decision_id,
                        usage=response.usage,
                        latency_ms=response.latency_ms,
                        retry_count=attempt,
                        fallback_count=fallback_idx,
                        success=True,
                    )
                    return response, decision
                except ProviderError as exc:
                    last_error = exc
                    self._registry.record_failure(candidate.provider_id, error_kind=exc.kind)
                    if exc.retryable and attempt < self._max_retries:
                        backoff = self._base_backoff * (2**attempt)
                        jitter = random.uniform(0.0, backoff * 0.25)
                        time.sleep(backoff + jitter)
                        continue
                    self._record_usage(
                        session,
                        organization_id=org_id,
                        candidate=candidate,
                        capability=AICapability.CHAT,
                        decision_id=decision.decision_id,
                        usage=UsageMetadata(),
                        latency_ms=0.0,
                        retry_count=attempt,
                        fallback_count=fallback_idx,
                        success=False,
                        error_kind=exc.kind,
                    )
                    break

        assert last_error is not None
        raise last_error
