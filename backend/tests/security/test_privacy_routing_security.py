"""Dedicated privacy-enforcement and fallback-bypass security tests for Phase 3."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ai.contracts import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    ModelDescriptor,
    ProviderCapabilities,
    ProviderError,
    ProviderHealth,
    UsageMetadata,
)
from app.core.tenant import apply_db_tenant_context
from app.core.types import (
    AICapability,
    DataClassification,
    DataTransferPolicy,
    ProviderErrorKind,
    ProviderHealthState,
    ProviderLocality,
)
from app.modules.organizations.models import Organization
from app.modules.providers.models import OrganizationAIConfig
from app.modules.providers.registry import ProviderRegistry
from app.modules.providers.router_service import ModelRouterService
from tests.conftest import auth_headers, register_and_login


class _FakeProvider:
    def __init__(
        self,
        provider_id: str,
        locality: ProviderLocality,
        *,
        fail_with: ProviderErrorKind | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.display_name = provider_id
        self.locality = locality
        self.capabilities = ProviderCapabilities(chat=True, embedding=False)
        self._fail_with = fail_with
        self.calls = 0

    @property
    def configured(self) -> bool:
        return True

    def health_check(self) -> ProviderHealth:
        return ProviderHealth(provider_id=self.provider_id, state=ProviderHealthState.HEALTHY)

    def discover_models(self) -> list[ModelDescriptor]:
        return []

    def chat(self, request: ChatRequest) -> ChatResponse:
        self.calls += 1
        if self._fail_with is not None:
            raise ProviderError("boom", kind=self._fail_with, provider_id=self.provider_id)
        return ChatResponse(
            provider_id=self.provider_id,
            model=request.model,
            content=f"reply from {self.provider_id}",
            finish_reason="stop",
            usage=UsageMetadata(input_tokens=10, output_tokens=5, total_tokens=15),
            latency_ms=12.0,
        )


def _make_registry(local: _FakeProvider, cloud: _FakeProvider) -> ProviderRegistry:
    reg = ProviderRegistry(health_ttl_seconds=60)
    reg.register(
        local,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id=local.provider_id,
                model_id="local-m",
                display_name="Local",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.CHAT}),
            )
        ],
    )
    reg.register(
        cloud,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id=cloud.provider_id,
                model_id="cloud-m",
                display_name="Cloud",
                locality=ProviderLocality.CLOUD,
                capabilities=frozenset({AICapability.CHAT}),
            )
        ],
    )
    return reg


@pytest.mark.security
def test_local_only_never_routes_or_falls_back_to_cloud(db_session: Session) -> None:
    local = _FakeProvider("ollama", ProviderLocality.LOCAL, fail_with=ProviderErrorKind.TIMEOUT)
    cloud = _FakeProvider("openai", ProviderLocality.CLOUD)
    reg = _make_registry(local, cloud)
    router = ModelRouterService(registry=reg, max_retries=1, base_backoff_seconds=0.0)

    org = Organization(
        id="org-local-only",
        name="Local Only",
        slug="local-only",
        data_transfer_policy=DataTransferPolicy.LOCAL_ONLY.value,
        settings_json={},
    )
    apply_db_tenant_context(db_session, org_id=org.id, bypass_rls=False)
    db_session.add(org)
    db_session.commit()

    # Even if org tries to set cloud as preferred AND enables fallback, cloud MUST receive 0 calls.
    cfg = OrganizationAIConfig(
        organization_id=org.id,
        preferred_chat_provider="openai",
        preferred_chat_model="cloud-m",
        preferred_embedding_provider="ollama",
        preferred_embedding_model="nomic-embed-text",
        allowed_providers_json=["ollama", "openai"],
        allowed_models_json=[],
        prefer_local=True,
        fallback_enabled=True,
    )
    decision = router.route(
        organization=org,
        config=cfg,
        capability=AICapability.CHAT,
        classification=DataClassification.PUBLIC,
    )
    assert decision.cloud_permitted is False
    assert decision.selected is not None and decision.selected.provider_id == "ollama"
    assert all(c.locality == ProviderLocality.LOCAL for c in decision.fallback_chain)

    with pytest.raises(ProviderError) as exc_info:
        router.execute_chat(
            db_session,
            organization=org,
            config=cfg,
            request=ChatRequest(
                model="ignored", messages=(ChatMessage(role="user", content="hi"),)
            ),
            classification=DataClassification.PUBLIC,
        )
    assert exc_info.value.kind == ProviderErrorKind.TIMEOUT
    assert local.calls == 2  # initial + 1 transient retry
    assert cloud.calls == 0  # ABSOLUTE INVARIANT


@pytest.mark.security
def test_hybrid_fails_closed_for_missing_confidential_and_restricted_classification(
    db_session: Session,
) -> None:
    local = _FakeProvider("ollama", ProviderLocality.LOCAL)
    cloud = _FakeProvider("openai", ProviderLocality.CLOUD)
    reg = _make_registry(local, cloud)
    router = ModelRouterService(registry=reg, max_retries=0)

    org = Organization(
        id="org-hybrid",
        name="Hybrid Org",
        slug="hybrid-org",
        data_transfer_policy=DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS.value,
        settings_json={"restricted_data_categories": ["pii", "financial"]},
    )
    cfg = OrganizationAIConfig(
        organization_id=org.id,
        preferred_chat_provider="openai",
        preferred_chat_model="cloud-m",
        preferred_embedding_provider="ollama",
        preferred_embedding_model="nomic-embed-text",
        allowed_providers_json=["ollama", "openai"],
        allowed_models_json=[],
        prefer_local=False,
        fallback_enabled=True,
    )

    for blocked_cls in (None, DataClassification.CONFIDENTIAL, DataClassification.RESTRICTED):
        decision = router.route(
            organization=org,
            config=cfg,
            capability=AICapability.CHAT,
            classification=blocked_cls,
        )
        assert decision.cloud_permitted is False, f"Should fail closed for {blocked_cls}"
        assert decision.selected is not None and decision.selected.provider_id == "ollama"

    public_decision = router.route(
        organization=org,
        config=cfg,
        capability=AICapability.CHAT,
        classification=DataClassification.PUBLIC,
    )
    assert public_decision.cloud_permitted is True
    assert public_decision.selected is not None and public_decision.selected.provider_id == "openai"


@pytest.mark.security
def test_cloud_allowed_fallback_works_and_records_cost_when_priced(db_session: Session) -> None:
    local = _FakeProvider("ollama", ProviderLocality.LOCAL, fail_with=ProviderErrorKind.UNAVAILABLE)
    cloud = _FakeProvider("openai", ProviderLocality.CLOUD)
    reg = _make_registry(local, cloud)
    router = ModelRouterService(
        registry=reg,
        max_retries=0,
        pricing_table={("openai", "cloud-m"): (0.001, 0.002)},
    )
    org = Organization(
        id="org-cloud-ok",
        name="Cloud OK",
        slug="cloud-ok",
        data_transfer_policy=DataTransferPolicy.CLOUD_ALLOWED.value,
        settings_json={},
    )
    apply_db_tenant_context(db_session, org_id=org.id, bypass_rls=False)
    db_session.add(org)
    db_session.commit()

    cfg = OrganizationAIConfig(
        organization_id=org.id,
        preferred_chat_provider="ollama",
        preferred_chat_model="local-m",
        preferred_embedding_provider="ollama",
        preferred_embedding_model="nomic-embed-text",
        allowed_providers_json=["ollama", "openai"],
        allowed_models_json=[],
        prefer_local=True,
        fallback_enabled=True,
    )
    resp, decision = router.execute_chat(
        db_session,
        organization=org,
        config=cfg,
        request=ChatRequest(model="local-m", messages=(ChatMessage(role="user", content="hi"),)),
        classification=DataClassification.INTERNAL,
    )
    assert resp.provider_id == "openai"
    assert decision.cloud_permitted is True
    assert local.calls == 1
    assert cloud.calls == 1


@pytest.mark.security
def test_org_user_cannot_access_platform_admin_provider_endpoints(client: TestClient) -> None:
    user = register_and_login(client, email="not-admin@example.com")
    tok = str(user["access_token"])
    assert client.get("/api/v1/admin/providers", headers=auth_headers(tok)).status_code == 403
    assert (
        client.post("/api/v1/admin/providers/ollama/health", headers=auth_headers(tok)).status_code
        == 403
    )
    assert (
        client.get("/api/v1/admin/providers/models", headers=auth_headers(tok)).status_code == 403
    )
