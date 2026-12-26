"""Phase 3.1 security regression tests: fail-closed classification, reindex authz & SSRF DNS."""

import socket
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.contracts import (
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
    DataClassification,
    DataTransferPolicy,
    ProviderErrorKind,
    ProviderHealthState,
    ProviderLocality,
    ReindexStatus,
)
from app.modules.audit.models import AuditEvent
from app.modules.knowledge.models import ChunkEmbedding
from app.modules.organizations.models import Organization
from app.modules.providers.models import OrganizationAIConfig
from app.modules.providers.registry import ProviderRegistry
from app.modules.providers.reindex import EmbeddingReindexService
from tests.conftest import auth_headers, create_org, register_and_login


class _CountingEmbedProvider:
    def __init__(
        self,
        provider_id: str,
        locality: ProviderLocality,
        *,
        configured: bool = True,
        supports_embed: bool = True,
        fail: bool = False,
        bad_dim: bool = False,
    ) -> None:
        self.provider_id = provider_id
        self.display_name = provider_id
        self.locality = locality
        self.capabilities = ProviderCapabilities(chat=True, embedding=supports_embed)
        self._configured = configured
        self._fail = fail
        self._bad_dim = bad_dim
        self.calls = 0

    @property
    def configured(self) -> bool:
        return self._configured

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
        self.calls += 1
        if self._fail:
            raise RuntimeError("simulated embedder outage")
        actual_dim = dimensions + 1 if self._bad_dim else dimensions
        res = DeterministicTestEmbeddingProvider(dimensions=actual_dim).embed_texts(texts)
        return EmbeddingBatchResult(
            identity=self.embedding_identity(model=model, dimensions=actual_dim),
            vectors=res.vectors,
        )


def _mock_dns(ip: str):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, 443))]


@pytest.mark.security
def test_ssrf_validation_handles_dns_ipv6_mapped_multicast_and_allowlist() -> None:
    # Public DNS allowed
    with patch("app.ai.contracts.socket.getaddrinfo", return_value=_mock_dns("93.184.216.34")):
        assert (
            validate_provider_base_url("https://api.example.com", resolve_dns=True)
            == "https://api.example.com"
        )

    # Hostname resolving to private/loopback/link-local/multicast/unspecified/IPv4-mapped IPv6
    for bad_ip in (
        "10.0.0.1",
        "172.16.0.5",
        "192.168.1.10",
        "127.0.0.1",
        "169.254.169.254",
        "::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "224.0.0.1",
        "0.0.0.0",
    ):
        with (
            patch("app.ai.contracts.socket.getaddrinfo", return_value=_mock_dns(bad_ip)),
            pytest.raises(ValidationAppError),
        ):
            validate_provider_base_url("https://evil.example.com", resolve_dns=True)

    # DNS resolution failure fails closed
    with (
        patch("app.ai.contracts.socket.getaddrinfo", side_effect=socket.gaierror("nope")),
        pytest.raises(ValidationAppError),
    ):
        validate_provider_base_url("https://unresolvable.example.com", resolve_dns=True)

    # Hostname allowlist blocks unlisted hosts
    with pytest.raises(ValidationAppError):
        validate_provider_base_url(
            "https://other.example.com",
            allowed_hostnames=frozenset({"api.openai.com"}),
        )


@pytest.mark.security
def test_reindex_blocks_missing_classification_and_unauthorized_provider_or_model(
    client: TestClient, db_session: Session
) -> None:
    alice = register_and_login(client, email="p31-alice@example.com")
    tok = str(alice["access_token"])
    org_payload = create_org(
        client,
        token=tok,
        name="Hybrid P31",
        slug="hybrid-p31",
        policy=DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS.value,
        restricted_categories=["pii", "financial"],
    )
    org_id = str(org_payload["id"])

    cloud = _CountingEmbedProvider("openai", ProviderLocality.CLOUD)
    disabled_local = _CountingEmbedProvider("disabled_local", ProviderLocality.LOCAL)
    unconf_local = _CountingEmbedProvider("unconf_local", ProviderLocality.LOCAL, configured=False)
    chat_only = _CountingEmbedProvider("chat_only", ProviderLocality.LOCAL, supports_embed=False)

    reg = ProviderRegistry()
    reg.register(cloud, enabled=True)
    reg.register(disabled_local, enabled=False)
    reg.register(unconf_local, enabled=True)
    reg.register(chat_only, enabled=True)

    svc = EmbeddingReindexService(registry=reg)
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    org = db_session.get(Organization, org_id)
    assert org is not None

    cfg = OrganizationAIConfig(
        organization_id=org_id,
        preferred_chat_provider="ollama",
        preferred_chat_model="llama3.2",
        preferred_embedding_provider="ollama",
        preferred_embedding_model="nomic-embed-text",
        allowed_providers_json=["openai", "disabled_local", "unconf_local", "chat_only"],
        allowed_models_json=["allowed-embed-v1"],
    )

    # 1. Missing classification MUST stay None and fail closed for cloud under HYBRID!
    for cls in (None, DataClassification.CONFIDENTIAL, DataClassification.RESTRICTED):
        with pytest.raises(ProviderError) as exc:
            svc.run_reindex(
                db_session,
                organization=org,
                config=cfg,
                target_provider="openai",
                target_model="allowed-embed-v1",
                target_dimensions=32,
                requested_by_user_id=None,
                classification=cls,
            )
        assert exc.value.kind == ProviderErrorKind.POLICY_REJECTED
    assert cloud.calls == 0

    # 2. Disallowed model blocked
    with pytest.raises(ProviderError) as exc:
        svc.run_reindex(
            db_session,
            organization=org,
            config=cfg,
            target_provider="openai",
            target_model="disallowed-model",
            target_dimensions=32,
            requested_by_user_id=None,
            classification=DataClassification.PUBLIC,
        )
    assert exc.value.kind == ProviderErrorKind.POLICY_REJECTED
    assert cloud.calls == 0

    # 3. Disallowed provider blocked
    cfg_no_cloud = OrganizationAIConfig(
        organization_id=org_id,
        preferred_chat_provider="ollama",
        preferred_chat_model="llama3.2",
        preferred_embedding_provider="ollama",
        preferred_embedding_model="nomic-embed-text",
        allowed_providers_json=["ollama"],
        allowed_models_json=[],
    )
    with pytest.raises(ProviderError) as exc:
        svc.run_reindex(
            db_session,
            organization=org,
            config=cfg_no_cloud,
            target_provider="openai",
            target_model="allowed-embed-v1",
            target_dimensions=32,
            requested_by_user_id=None,
            classification=DataClassification.PUBLIC,
        )
    assert exc.value.kind == ProviderErrorKind.POLICY_REJECTED
    assert cloud.calls == 0

    # 4. Disabled, unconfigured, and non-embedding providers blocked
    for pid, expected_kind in (
        ("disabled_local", ProviderErrorKind.UNAVAILABLE),
        ("unconf_local", ProviderErrorKind.UNAVAILABLE),
        ("chat_only", ProviderErrorKind.CAPABILITY_UNSUPPORTED),
    ):
        with pytest.raises(ProviderError) as exc:
            svc.run_reindex(
                db_session,
                organization=org,
                config=cfg,
                target_provider=pid,
                target_model="allowed-embed-v1",
                target_dimensions=32,
                requested_by_user_id=None,
                classification=DataClassification.INTERNAL,
            )
        assert exc.value.kind == expected_kind
    assert disabled_local.calls == 0
    assert unconf_local.calls == 0
    assert chat_only.calls == 0

    # 5. Audit events recorded for denials
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    actions = {
        e.action
        for e in db_session.execute(select(AuditEvent).where(AuditEvent.organization_id == org_id))
        .scalars()
        .all()
    }
    assert "ai_reindex.policy_rejected" in actions
    assert "ai_reindex.authz_denied" in actions


@pytest.mark.security
def test_failed_reindex_preserves_existing_embeddings_and_records_failed_job(
    client: TestClient, db_session: Session
) -> None:
    alice = register_and_login(client, email="p31-fail@example.com")
    tok = str(alice["access_token"])
    org = create_org(client, token=tok, name="Fail Safe Org", slug="fail-safe-org")
    org_id = str(org["id"])

    up = client.post(
        f"/api/v1/organizations/{org_id}/documents",
        headers=auth_headers(tok),
        files={"file": ("doc.md", b"# Policy\n\nKeep valid vectors intact.", "text/markdown")},
    )
    assert up.status_code == 201

    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    before_count = len(
        db_session.execute(select(ChunkEmbedding).where(ChunkEmbedding.organization_id == org_id))
        .scalars()
        .all()
    )
    assert before_count >= 1
    org_row = db_session.get(Organization, org_id)
    assert org_row is not None
    cfg = OrganizationAIConfig(
        organization_id=org_id,
        preferred_chat_provider="ollama",
        preferred_chat_model="llama3.2",
        preferred_embedding_provider="ollama",
        preferred_embedding_model="nomic-embed-text",
        allowed_providers_json=["ollama"],
        allowed_models_json=[],
    )

    failing = _CountingEmbedProvider("ollama", ProviderLocality.LOCAL, fail=True)
    reg = ProviderRegistry()
    reg.register(
        failing,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id="broken-v2",
                display_name="Broken v2",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=32,
            )
        ],
    )
    job = EmbeddingReindexService(registry=reg).run_reindex(
        db_session,
        organization=org_row,
        config=cfg,
        target_provider="ollama",
        target_model="broken-v2",
        target_dimensions=32,
        requested_by_user_id=None,
    )
    assert job.status == ReindexStatus.FAILED.value
    assert job.failed_chunks >= 1

    # Bad dimension response is also rejected before writing vectors
    bad_dim = _CountingEmbedProvider("ollama", ProviderLocality.LOCAL, bad_dim=True)
    reg2 = ProviderRegistry()
    reg2.register(
        bad_dim,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id="bad-dim-v2",
                display_name="Bad Dim v2",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=32,
            )
        ],
    )
    job2 = EmbeddingReindexService(registry=reg2).run_reindex(
        db_session,
        organization=org_row,
        config=cfg,
        target_provider="ollama",
        target_model="bad-dim-v2",
        target_dimensions=32,
        requested_by_user_id=None,
    )
    assert job2.status == ReindexStatus.FAILED.value

    # Original valid vectors remain completely untouched
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    after_count = len(
        db_session.execute(select(ChunkEmbedding).where(ChunkEmbedding.organization_id == org_id))
        .scalars()
        .all()
    )
    assert after_count == before_count
