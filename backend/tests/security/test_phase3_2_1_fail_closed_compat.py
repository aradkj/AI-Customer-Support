"""Phase 3.2.1 fail-closed embedding compatibility & provider identity verification tests."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.adapters.openai_compatible import OpenAICompatibleProvider
from app.ai.contracts import (
    ModelDescriptor,
    ProviderCapabilities,
    ProviderError,
    ProviderHealth,
)
from app.ai.embeddings import (
    DeterministicTestEmbeddingProvider,
    EmbeddingBatchResult,
    EmbeddingIdentity,
    OllamaEmbeddingProvider,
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
from app.modules.providers.models import EmbeddingReindexJob, OrganizationAIConfig
from app.modules.providers.registry import ProviderRegistry
from app.modules.providers.reindex import EmbeddingReindexService
from tests.conftest import auth_headers, create_org, register_and_login


class _UnverifiedIdentityProvider:
    provider_id = "ollama"
    display_name = "Unverified Embedder"
    locality = ProviderLocality.LOCAL
    capabilities = ProviderCapabilities(chat=False, embedding=True)

    def __init__(self) -> None:
        self.calls = 0

    @property
    def configured(self) -> bool:
        return True

    def health_check(self) -> ProviderHealth:
        return ProviderHealth(provider_id=self.provider_id, state=ProviderHealthState.HEALTHY)

    def discover_models(self) -> list[ModelDescriptor]:
        return []

    def embed(self, texts: list[str], *, model: str, dimensions: int) -> EmbeddingBatchResult:
        self.calls += 1
        res = DeterministicTestEmbeddingProvider(dimensions=dimensions).embed_texts(texts)
        return EmbeddingBatchResult(
            identity=EmbeddingIdentity(
                provider=self.provider_id,
                model=model,
                dimensions=dimensions,
                identity_verified=False,
                identity_source="request_declared",
                reported_model=None,
            ),
            vectors=res.vectors,
        )


@pytest.mark.security
def test_hostname_prefix_spoof_rejected_by_exact_match() -> None:
    with pytest.raises(ValidationAppError):
        OpenAICompatibleProvider(
            base_url="https://api.openai.com.evil.example",
            api_key="sk-test",
        )


@pytest.mark.security
def test_openai_and_ollama_adapters_verify_reported_model_identity() -> None:
    # OpenAI-compatible: matching reported model -> identity_verified=True
    cloud = OpenAICompatibleProvider(api_key="sk-test-placeholder")
    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {
        "model": "text-embedding-3-small",
        "data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}],
    }
    mock_ctx = MagicMock()
    mock_ctx.__enter__.return_value.post.return_value = ok_resp
    with patch("app.ai.adapters.openai_compatible.httpx.Client", return_value=mock_ctx):
        res = cloud.embed(["hello"], model="text-embedding-3-small", dimensions=3)
    assert res.identity.identity_verified is True
    assert res.identity.identity_source == "provider_response"
    assert res.identity.reported_model == "text-embedding-3-small"

    # OpenAI-compatible: mismatched reported model -> rejected
    bad_resp = MagicMock(status_code=200)
    bad_resp.json.return_value = {
        "model": "other-model",
        "data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}],
    }
    mock_ctx.__enter__.return_value.post.return_value = bad_resp
    with (
        patch("app.ai.adapters.openai_compatible.httpx.Client", return_value=mock_ctx),
        pytest.raises(ProviderError) as exc,
    ):
        cloud.embed(["hello"], model="text-embedding-3-small", dimensions=3)
    assert exc.value.kind == ProviderErrorKind.INVALID_RESPONSE

    # OpenAI-compatible: missing reported model -> identity_verified=False (honest)
    missing_resp = MagicMock(status_code=200)
    missing_resp.json.return_value = {
        "data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}],
    }
    mock_ctx.__enter__.return_value.post.return_value = missing_resp
    with patch("app.ai.adapters.openai_compatible.httpx.Client", return_value=mock_ctx):
        res_unv = cloud.embed(["hello"], model="text-embedding-3-small", dimensions=3)
    assert res_unv.identity.identity_verified is False
    assert res_unv.identity.identity_source == "request_declared"

    # Ollama: :latest tag accepted for untagged request; mismatched model rejected
    ollama = OllamaEmbeddingProvider(
        base_url="http://localhost:11434", model="nomic-embed-text", dimensions=3
    )
    ol_ok = MagicMock(status_code=200)
    ol_ok.json.return_value = {
        "model": "nomic-embed-text:latest",
        "embeddings": [[0.1, 0.2, 0.3]],
    }
    ol_ctx = MagicMock()
    ol_ctx.__enter__.return_value.post.return_value = ol_ok
    with patch("app.ai.embeddings.httpx.Client", return_value=ol_ctx):
        ol_res = ollama.embed_texts(["hello"])
    assert ol_res.identity.identity_verified is True
    assert ol_res.identity.reported_model == "nomic-embed-text:latest"

    ol_bad = MagicMock(status_code=200)
    ol_bad.json.return_value = {
        "model": "mxbai-embed-large:latest",
        "embeddings": [[0.1, 0.2, 0.3]],
    }
    ol_ctx.__enter__.return_value.post.return_value = ol_bad
    with (
        patch("app.ai.embeddings.httpx.Client", return_value=ol_ctx),
        pytest.raises(ValidationAppError) as ol_exc,
    ):
        ollama.embed_texts(["hello"])
    assert ol_exc.value.code == "model_identity_mismatch"


@pytest.mark.security
def test_reindex_rejects_unknown_model_unknown_dims_and_unverified_identity(
    client: TestClient, db_session: Session
) -> None:
    alice = register_and_login(client, email="p321-alice@example.com")
    tok = str(alice["access_token"])
    org = create_org(client, token=tok, name="FailClosed Org", slug="failclosed-org")
    org_id = str(org["id"])

    up = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=auth_headers(tok),
        files={"file": ("doc.md", b"# Guide\n\nFail-closed test content.", "text/markdown")},
    )
    assert up.status_code == 201

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    before_emb = len(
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

    provider = _UnverifiedIdentityProvider()
    reg = ProviderRegistry()
    reg.register(
        provider,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id="dims-unknown-model",
                display_name="Unknown Dims",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=None,
            ),
            ModelDescriptor(
                provider_id="ollama",
                model_id="verified-meta-unverified-resp",
                display_name="Verified Meta",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=32,
            ),
        ],
    )
    svc = EmbeddingReindexService(registry=reg)

    # 1. Unknown model descriptor rejected BEFORE dispatch (no job created)
    with pytest.raises(ProviderError) as exc_unknown:
        svc.run_reindex(
            db_session,
            organization=org_row,
            config=cfg,
            target_provider="ollama",
            target_model="unregistered-model",
            target_dimensions=32,
            requested_by_user_id=None,
        )
    assert exc_unknown.value.kind == ProviderErrorKind.MODEL_NOT_FOUND
    assert provider.calls == 0

    # 2. Unknown embedding_dimensions=None rejected BEFORE dispatch (no job created)
    with pytest.raises(ProviderError) as exc_dims:
        svc.run_reindex(
            db_session,
            organization=org_row,
            config=cfg,
            target_provider="ollama",
            target_model="dims-unknown-model",
            target_dimensions=32,
            requested_by_user_id=None,
        )
    assert exc_dims.value.kind == ProviderErrorKind.INVALID_REQUEST
    assert "unverified" in exc_dims.value.message.lower()
    assert provider.calls == 0

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    assert (
        db_session.execute(
            select(EmbeddingReindexJob).where(EmbeddingReindexJob.organization_id == org_id)
        )
        .scalars()
        .all()
        == []
    )

    # 3. Unverified provider response identity fails job and persists zero new vectors
    job = svc.run_reindex(
        db_session,
        organization=org_row,
        config=cfg,
        target_provider="ollama",
        target_model="verified-meta-unverified-resp",
        target_dimensions=32,
        requested_by_user_id=None,
    )
    assert job.status == ReindexStatus.FAILED.value
    assert provider.calls == 1

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    after_emb = len(
        db_session.execute(select(ChunkEmbedding).where(ChunkEmbedding.organization_id == org_id))
        .scalars()
        .all()
    )
    assert after_emb == before_emb
