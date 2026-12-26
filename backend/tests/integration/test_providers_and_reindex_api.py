"""Integration tests for org AI config, route preview, usage isolation, and reindexing."""

import pytest
from fastapi.testclient import TestClient

from app.ai.contracts import (
    ModelDescriptor,
    ProviderCapabilities,
    ProviderHealth,
)
from app.ai.embeddings import (
    DeterministicTestEmbeddingProvider,
    EmbeddingBatchResult,
    EmbeddingIdentity,
)
from app.core.types import AICapability, ProviderHealthState, ProviderLocality
from tests.conftest import auth_headers, create_org, register_and_login


class _MockLocalEmbedProvider:
    provider_id = "ollama"
    display_name = "Mock Ollama"
    locality = ProviderLocality.LOCAL
    capabilities = ProviderCapabilities(chat=True, embedding=True)

    def __init__(self, *, fail: bool = False) -> None:
        self._fail = fail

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
            model=model,
            dimensions=dimensions,
            identity_verified=True,
            identity_source="provider_response",
            reported_model=model,
        )

    def embed(self, texts: list[str], *, model: str, dimensions: int) -> EmbeddingBatchResult:
        if self._fail:
            raise RuntimeError("embedder down")
        res = DeterministicTestEmbeddingProvider(dimensions=dimensions).embed_texts(texts)
        return EmbeddingBatchResult(
            identity=self.embedding_identity(model=model, dimensions=dimensions),
            vectors=res.vectors,
        )


@pytest.mark.integration
def test_org_ai_config_route_preview_usage_isolation_and_reindex(client: TestClient) -> None:
    alice = register_and_login(client, email="ai-alice@example.com")
    bob = register_and_login(client, email="ai-bob@example.com")
    alice_tok = str(alice["access_token"])
    bob_tok = str(bob["access_token"])

    org_a = create_org(client, token=alice_tok, name="AI Org A", slug="ai-org-a")
    org_b = create_org(client, token=bob_tok, name="AI Org B", slug="ai-org-b")
    org_a_id = str(org_a["id"])
    org_b_id = str(org_b["id"])

    # Default config is safe local-only
    default_cfg = client.get(
        f"/api/v1/organizations/{org_a_id}/ai/config",
        headers=auth_headers(alice_tok),
    )
    assert default_cfg.status_code == 200
    assert default_cfg.json()["allowed_providers"] == ["ollama"]

    # Reject unknown provider
    bad = client.put(
        f"/api/v1/organizations/{org_a_id}/ai/config",
        headers=auth_headers(alice_tok),
        json={
            "preferred_chat_provider": "nonexistent",
            "preferred_chat_model": "x",
            "preferred_embedding_provider": "ollama",
            "preferred_embedding_model": "nomic-embed-text",
            "allowed_providers": ["nonexistent", "ollama"],
        },
    )
    assert bad.status_code == 400

    # Valid update
    ok = client.put(
        f"/api/v1/organizations/{org_a_id}/ai/config",
        headers=auth_headers(alice_tok),
        json={
            "preferred_chat_provider": "ollama",
            "preferred_chat_model": "llama3.2",
            "preferred_embedding_provider": "ollama",
            "preferred_embedding_model": "new-embed-v2",
            "preferred_embedding_dimensions": 32,
            "allowed_providers": ["ollama"],
            "prefer_local": True,
            "fallback_enabled": True,
        },
    )
    assert ok.status_code == 200

    # Register deterministic healthy local provider with explicit model metadata
    registry = client.app.state.provider_registry  # type: ignore[attr-defined]
    registry.register(
        _MockLocalEmbedProvider(),
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id="llama3.2",
                display_name="Llama 3.2",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.CHAT}),
            ),
            ModelDescriptor(
                provider_id="ollama",
                model_id="new-embed-v2",
                display_name="New Embed v2",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=32,
            ),
        ],
    )

    # Route preview returns explainable decision without prompt content
    preview = client.post(
        f"/api/v1/organizations/{org_a_id}/ai/route-preview",
        headers=auth_headers(alice_tok),
        json={"capability": "chat", "classification": "internal"},
    )
    assert preview.status_code == 200
    assert preview.json()["cloud_permitted"] is False
    assert preview.json()["selected"]["provider_id"] == "ollama"

    # Cross-tenant access to Org A AI config / usage denied for Bob
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/ai/config",
            headers=auth_headers(bob_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_a_id}/ai/usage",
            headers=auth_headers(bob_tok),
        ).status_code
        == 403
    )
    assert org_b_id != org_a_id

    # Upload a document in Org A so chunks exist, then reindex into a new model space
    up = client.post(
        f"/api/v1/organizations/{org_a_id}/documents",
        headers=auth_headers(alice_tok),
        files={"file": ("kb.md", b"# FAQ\n\nSupport hours are Monday to Friday.", "text/markdown")},
    )
    assert up.status_code == 201

    status_before = client.get(
        f"/api/v1/organizations/{org_a_id}/ai/embedding-status",
        headers=auth_headers(alice_tok),
    ).json()
    assert status_before["requires_reindex"] is True

    reindex = client.post(
        f"/api/v1/organizations/{org_a_id}/ai/reindex",
        headers=auth_headers(alice_tok),
        json={
            "target_provider": "ollama",
            "target_model": "new-embed-v2",
            "target_dimensions": 32,
        },
    )
    assert reindex.status_code == 201, reindex.text
    assert reindex.json()["status"] == "succeeded"
    assert reindex.json()["processed_chunks"] >= 1

    # Existing original vectors preserved alongside new space!
    status_after = client.get(
        f"/api/v1/organizations/{org_a_id}/ai/embedding-status",
        headers=auth_headers(alice_tok),
    ).json()
    assert status_after["requires_reindex"] is False
    assert len(status_after["existing_spaces"]) == 2
