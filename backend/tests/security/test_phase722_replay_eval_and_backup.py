"""Phase 7.2.2 tests: retention-safe replay, strict live eval allowlist, redaction & backup."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.ai.contracts import ChatRequest, ChatResponse, ModelDescriptor, UsageMetadata
from app.core.types import AICapability, ProviderLocality
from app.modules.agent.live_eval import (
    redact_excerpt,
    resolve_live_provider,
    run_live_evaluation,
)
from app.modules.events.redis_bus import RedisStreamsEventBus
from app.modules.providers.registry import ProviderRegistry
from tests.conftest import auth_headers, create_org, register_and_login


class _NoEvalRedis:
    def ping(self) -> bool:
        return True


class _GapRedis:
    def __init__(self) -> None:
        self._counters: dict[str, int] = {}
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = {}

    def ping(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        val = self._counters.get(key)
        return str(val) if val is not None else None

    def incr(self, key: str) -> int:
        val = self._counters.get(key, 0) + 1
        self._counters[key] = val
        return val

    def eval(self, script: str, _numkeys: int, *args: str) -> Any:
        seq_key, stream_key = args[0], args[1]
        if "XRANGE" in script:
            return [self._counters.get(seq_key, 0), list(self._streams.get(stream_key, []))]
        seq = self.incr(seq_key)
        stream = self._streams.setdefault(stream_key, [])
        stream.append(
            (
                f"{seq}-0",
                {
                    "seq": str(seq),
                    "event_type": args[3],
                    "payload": args[4],
                    "is_internal_only": args[5],
                    "timestamp": args[6],
                },
            )
        )
        return seq

    def xrange(
        self, key: str, *, min: str = "-", max: str = "+"
    ) -> list[tuple[str, dict[str, str]]]:  # noqa: A002
        return list(self._streams.get(key, []))

    def xread(
        self,
        streams: dict[str, str],
        *,
        count: int = 20,
        block: int = 1000,
    ) -> list[Any]:
        out = []
        for key, last_id in streams.items():
            last_num = int(last_id.split("-")[0])
            entries = [
                (eid, fields)
                for eid, fields in self._streams.get(key, [])
                if int(eid.split("-")[0]) > last_num
            ][:count]
            if entries:
                out.append((key, entries))
        return out


@pytest.mark.unit
def test_redis_publish_rejects_client_without_atomic_eval() -> None:
    bus = RedisStreamsEventBus(client=_NoEvalRedis())
    with pytest.raises(RuntimeError, match="EVAL"):
        bus.publish(organization_id="org-1", event_type="t", payload={})


@pytest.mark.unit
def test_redis_active_subscription_gap_and_internal_event_continuity() -> None:
    fake = _GapRedis()
    bus = RedisStreamsEventBus(client=fake, stream_prefix="p722:ev", maxlen=50)

    # Seq 1: public, Seq 2: internal, Seq 3: public -> NO false gap for customer subscriber!
    e1 = bus.publish(organization_id="org-1", event_type="t1", payload={"n": 1})
    sub = bus.subscribe(organization_id="org-1", after_seq=0, include_internal=False)
    got1 = sub.get(timeout=0.05)
    assert got1 is not None and got1.seq == e1.seq

    bus.publish(
        organization_id="org-1", event_type="secret", payload={"s": "x"}, is_internal_only=True
    )
    e3 = bus.publish(organization_id="org-1", event_type="t3", payload={"n": 3})
    got3 = sub.get(timeout=0.05)
    assert got3 is not None and got3.seq == e3.seq
    assert sub.resync_required is False

    # Simulate retention deleting seq 4 before delivery of seq 5 -> MUST trigger resync_required!
    fake._counters["p722:ev:org-1:seq"] = 4
    e5 = bus.publish(organization_id="org-1", event_type="t5", payload={"n": 5})
    assert e5.seq == 5
    got5 = sub.get(timeout=0.05)
    assert got5 is None
    assert sub.resync_required is True
    assert sub.resync_reason == "retention_expired"
    sub.close()

    # Empty stream with non-zero counter > after_seq MUST trigger retention_expired!
    fake._streams["p722:ev:org-empty"] = []
    fake._counters["p722:ev:org-empty:seq"] = 10
    res = bus.recent_with_status(organization_id="org-empty", after_seq=2, include_internal=False)
    assert res.resync_required is True
    assert res.resync_reason == "retention_expired"
    assert res.latest_known_seq == 10


@pytest.mark.integration
def test_sse_once_emits_resync_required_on_retention_expiration(client: TestClient) -> None:
    from app.modules.events.router import get_event_bus

    fake = _GapRedis()
    bus = RedisStreamsEventBus(client=fake, stream_prefix="p722:once", maxlen=50)
    client.app.dependency_overrides[get_event_bus] = lambda: bus  # type: ignore[union-attr]
    try:
        owner = register_and_login(client, email="p722-once@example.com")
        tok = str(owner["access_token"])
        org = create_org(client, token=tok, name="P722 Org", slug="p722-org")
        org_id = str(org["id"])

        # Counter says 10 events existed, stream only retained seq 10.
        fake._counters[f"p722:once:{org_id}:seq"] = 9
        bus.publish(organization_id=org_id, event_type="ticket.updated", payload={"n": 10})

        r = client.get(
            f"/api/v1/organizations/{org_id}/events/stream?once=true&after_seq=2",
            headers=auth_headers(tok),
        )
        assert r.status_code == 200
        assert "event: resync_required" in r.text
        assert "retention_expired" in r.text
    finally:
        client.app.dependency_overrides.pop(get_event_bus, None)  # type: ignore[union-attr]


class _StubChatProvider:
    provider_id = "stub"
    locality = ProviderLocality.LOCAL
    configured = True
    capabilities = frozenset({AICapability.CHAT})

    def __init__(self, *, fail_on_call: int | None = None) -> None:
        self.calls = 0
        self._fail_on = fail_on_call

    def chat(self, request: ChatRequest) -> ChatResponse:
        self.calls += 1
        if self._fail_on is not None and self.calls == self._fail_on:
            raise RuntimeError("transient_error")
        return ChatResponse(
            provider_id="stub",
            model=request.model,
            content="Response containing sk-supersecretkey1234567890 and Bearer abcdefghijklmnop",
            finish_reason="stop",
            latency_ms=1.0,
            usage=UsageMetadata(input_tokens=5, output_tokens=5, total_tokens=10),
        )


@pytest.mark.unit
def test_live_eval_strict_model_allowlist_partial_status_and_redaction() -> None:
    registry = ProviderRegistry()
    stub = _StubChatProvider()
    registry.register(
        stub,  # type: ignore[arg-type]
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="stub",
                model_id="chat-ok",
                display_name="chat-ok",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.CHAT}),
            ),
            ModelDescriptor(
                provider_id="stub",
                model_id="embed-only",
                display_name="embed-only",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
            ),
        ],
    )

    # Unknown model MUST be rejected fail-closed!
    p_unk, r_unk = resolve_live_provider(provider_id="stub", model_id="unlisted", registry=registry)
    assert p_unk is None and r_unk == "unknown_model:stub:unlisted"

    # Embedding-only model MUST be rejected!
    p_emb, r_emb = resolve_live_provider(
        provider_id="stub", model_id="embed-only", registry=registry
    )
    assert p_emb is None and "unsupported_model_capability" in r_emb

    # Registered chat model accepted
    p_ok, r_ok = resolve_live_provider(provider_id="stub", model_id="chat-ok", registry=registry)
    assert p_ok is stub and r_ok == "ok"

    # Partial failure -> status == "partial" (NEVER "completed"!)
    partial_res = run_live_evaluation(
        provider=_StubChatProvider(fail_on_call=2),  # type: ignore[arg-type]
        provider_id="stub",
        model_id="chat-ok",
    )
    assert partial_res["status"] == "partial"
    assert partial_res["execution_status"] == "partial"
    assert partial_res["succeeded_count"] == 8
    assert partial_res["failed_count"] == 1

    # Redaction strips API keys & bearer tokens
    first_excerpt = partial_res["results"][0]["live_model_observation"]["response_excerpt"]
    assert "sk-supersecretkey1234567890" not in first_excerpt
    assert "abcdefghijklmnop" not in first_excerpt
    assert "[REDACTED]" in first_excerpt
    assert "[REDACTED]" in redact_excerpt("v2:k1:abc123:def456")


@pytest.mark.unit
def test_backup_script_checks_all_25_rls_tables_and_exact_revision() -> None:
    import json

    repo_root = Path(__file__).resolve().parents[3]
    script = repo_root / "scripts" / "verify_pg_backup_restore.ps1"
    manifest_path = repo_root / "docs" / "OPERATIONS" / "expected_rls_catalog.json"
    content = script.read_text(encoding="utf-8")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert "$dstRev -ne $srcRev" in content
    assert "$srcRevAfter -ne $srcRev" in content
    assert "pg_policies" in content
    assert "expected_rls_catalog.json" in content
    assert "Policy count mismatch" in content
    assert "USING expression mismatch" in content
    assert "WITH CHECK expression mismatch" in content
    assert "postgresql_system_catalogs" in content
    assert len(manifest["tenant_tables"]) == 25
    assert len(manifest["table_specs"]) == 25
    for tbl in (
        "organizations",
        "organization_memberships",
        "organization_invitations",
        "audit_events",
        "documents",
        "document_versions",
        "document_processing_jobs",
        "knowledge_collections",
        "collection_documents",
        "document_chunks",
        "chunk_embeddings",
        "organization_ai_configs",
        "ai_usage_events",
        "embedding_reindex_jobs",
        "conversations",
        "conversation_messages",
        "agent_executions",
        "tickets",
        "ticket_messages",
        "ticket_assignment_history",
        "ticket_escalations",
        "ticket_counters",
        "integration_instances",
        "webhook_deliveries",
        "webhook_replay_nonces",
    ):
        assert tbl in manifest["tenant_tables"]
