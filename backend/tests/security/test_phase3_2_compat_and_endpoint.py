"""Phase 3.2 security & compatibility regression tests.

Covers enforced default cloud endpoint policy, redirect blocking, mixed DNS rejection,
and model-level embedding capability/dimension/identity verification.
"""

import socket
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.adapters.openai_compatible import OpenAICompatibleProvider
from app.ai.contracts import (
    ChatMessage,
    ChatRequest,
    ModelDescriptor,
    ProviderCapabilities,
    ProviderError,
    ProviderHealth,
    validate_provider_base_url,
)
from app.ai.embeddings import (
    DeterministicTestEmbeddingProvider,
    EmbeddingBatchResult,
    EmbeddingIdentity,
)
from app.core.errors import ValidationAppError
from app.core.tenant import apply_db_tenant_context
from app.core.types import (
    AICapability,
    ProviderErrorKind,
    ProviderHealthState,
    ProviderLocality,
    ReindexStatus,
)
from app.modules.knowledge.models import ChunkEmbedding
from app.modules.organizations.models import Organization
from app.modules.providers.models import OrganizationAIConfig
from app.modules.providers.registry import ProviderRegistry
from app.modules.providers.reindex import EmbeddingReindexService
from tests.conftest import auth_headers, create_org, register_and_login


class _IdentityMismatchEmbedProvider:
    provider_id = "ollama"
    display_name = "Mismatch Provider"
    locality = ProviderLocality.LOCAL
    capabilities = ProviderCapabilities(chat=True, embedding=True)

    def __init__(self, *, returned_model: str | None = None) -> None:
        self._returned_model = returned_model
        self.calls = 0

    @property
    def configured(self) -> bool:
        return True

    def health_check(self) -> ProviderHealth:
        return ProviderHealth(provider_id=self.provider_id, state=ProviderHealthState.HEALTHY)

    def discover_models(self) -> list[ModelDescriptor]:
        return []

    def embedding_identity(self, *, model: str, dimensions: int) -> EmbeddingIdentity:
        return EmbeddingIdentity(
            provider=self.provider_id,
            model=self._returned_model or model,
            dimensions=dimensions,
            identity_verified=True,
            identity_source="provider_response",
            reported_model=self._returned_model or model,
        )

    def embed(self, texts: list[str], *, model: str, dimensions: int) -> EmbeddingBatchResult:
        self.calls += 1
        res = DeterministicTestEmbeddingProvider(dimensions=dimensions).embed_texts(texts)
        return EmbeddingBatchResult(
            identity=self.embedding_identity(model=model, dimensions=dimensions),
            vectors=res.vectors,
        )


@pytest.mark.security
def test_default_cloud_endpoint_enforces_allowlist_and_disables_redirects() -> None:
    # Default trusted OpenAI hostname succeeds without requiring live public DNS
    default_provider = OpenAICompatibleProvider(api_key="sk-test-placeholder")
    assert default_provider.configured is True

    # Arbitrary unlisted cloud hostname rejected by default
    with pytest.raises(ValidationAppError):
        OpenAICompatibleProvider(base_url="https://unlisted.example.com", api_key="sk-test")

    # Allowlisted custom hostname runs DNS check by default and rejects mixed public+private IPs
    mixed_dns = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.42", 443)),
    ]
    with (
        patch("app.ai.contracts.socket.getaddrinfo", return_value=mixed_dns),
        pytest.raises(ValidationAppError) as exc_info,
    ):
        OpenAICompatibleProvider(
            base_url="https://custom.example.com",
            api_key="sk-test",
            allowed_hostnames=frozenset({"custom.example.com"}),
        )
    assert exc_info.value.code == "ssrf_blocked"

    # Public-only DNS passes when explicitly allowlisted
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with patch("app.ai.contracts.socket.getaddrinfo", return_value=public_dns):
        custom = OpenAICompatibleProvider(
            base_url="https://custom.example.com",
            api_key="sk-test",
            allowed_hostnames=frozenset({"custom.example.com"}),
        )
        assert custom.configured is True

    # Verify httpx.Client is always constructed with follow_redirects=False
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "model": "gpt-4o-mini",
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {},
    }
    mock_ctx = MagicMock()
    mock_ctx.__enter__.return_value.post.return_value = mock_resp
    with patch("app.ai.adapters.openai_compatible.httpx.Client", return_value=mock_ctx) as ctor:
        default_provider.chat(
            ChatRequest(model="gpt-4o-mini", messages=(ChatMessage(role="user", content="hi"),))
        )
    assert ctor.call_args.kwargs.get("follow_redirects") is False

    # Direct validate_provider_base_url allows local only when explicitly opted in
    assert (
        validate_provider_base_url("http://localhost:11434", allow_private_host=True)
        == "http://localhost:11434"
    )


@pytest.mark.security
def test_embedding_model_compatibility_checks_capability_dimensions_and_identity(
    client: TestClient, db_session: Session
) -> None:
    alice = register_and_login(client, email="p32-alice@example.com")
    tok = str(alice["access_token"])
    org = create_org(client, token=tok, name="Compat Org", slug="compat-org")
    org_id = str(org["id"])

    up = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=auth_headers(tok),
        files={"file": ("doc.md", b"# Guide\n\nEmbedding compatibility test.", "text/markdown")},
    )
    assert up.status_code == 201

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    before_count = len(
        db_session.execute(select(ChunkEmbedding).where(ChunkEmbedding.organization_id == org_id))
        .scalars()
        .all()
    )
    org_row = db_session.get(Organization, org_id)
    assert org_row is not None
    cfg = OrganizationAIConfig(
        organization_id=org_id,
        preferred_chat_provider="ollama",
        preferred_chat_model="qwen2.5:7b-instruct",
        preferred_embedding_provider="ollama",
        preferred_embedding_model="nomic-embed-text",
        allowed_providers_json=["ollama"],
        allowed_models_json=[],
    )

    provider = _IdentityMismatchEmbedProvider()
    reg = ProviderRegistry()
    reg.register(
        provider,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id="chat-only-model",
                display_name="Chat Only",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.CHAT}),
            ),
            ModelDescriptor(
                provider_id="ollama",
                model_id="nomic-embed-text",
                display_name="Nomic Embed",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=768,
            ),
        ],
    )
    assert reg.get_model("other-provider", "nomic-embed-text") is None
    svc = EmbeddingReindexService(registry=reg)

    # 1. Chat-only model rejected BEFORE dispatch
    with pytest.raises(ProviderError) as exc1:
        svc.run_reindex(
            db_session,
            organization=org_row,
            config=cfg,
            target_provider="ollama",
            target_model="chat-only-model",
            target_dimensions=768,
            requested_by_user_id=None,
        )
    assert exc1.value.kind == ProviderErrorKind.CAPABILITY_UNSUPPORTED
    assert provider.calls == 0

    # 2. Declared dimension mismatch rejected BEFORE dispatch
    with pytest.raises(ProviderError) as exc2:
        svc.run_reindex(
            db_session,
            organization=org_row,
            config=cfg,
            target_provider="ollama",
            target_model="nomic-embed-text",
            target_dimensions=384,
            requested_by_user_id=None,
        )
    assert exc2.value.kind == ProviderErrorKind.INVALID_REQUEST
    assert provider.calls == 0

    # 3. Returned identity mismatch fails job and preserves existing valid embeddings
    mismatch_provider = _IdentityMismatchEmbedProvider(returned_model="wrong-model")
    reg_mismatch = ProviderRegistry()
    reg_mismatch.register(
        mismatch_provider,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id="nomic-embed-text",
                display_name="Nomic Embed",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=32,
            )
        ],
    )
    job = EmbeddingReindexService(registry=reg_mismatch).run_reindex(
        db_session,
        organization=org_row,
        config=cfg,
        target_provider="ollama",
        target_model="nomic-embed-text",
        target_dimensions=32,
        requested_by_user_id=None,
    )
    assert job.status == ReindexStatus.FAILED.value

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    after_count = len(
        db_session.execute(select(ChunkEmbedding).where(ChunkEmbedding.organization_id == org_id))
        .scalars()
        .all()
    )
    assert after_count == before_count
