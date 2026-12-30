"""Phase 7.2.3 tests: atomic Redis replay-to-live handoff, complete replay contract,
SSE route consistency, live eval quality separation, and canonical RLS catalog."""

import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.ai.contracts import ChatRequest, ChatResponse, UsageMetadata
from app.modules.agent.live_eval import (
    evaluate_case_response,
    exit_code_for_report,
    redact_excerpt,
    run_live_evaluation,
)
from app.modules.events.bus import InMemoryEventBus, ReplayStatus
from app.modules.events.redis_bus import RedisStreamsEventBus
from app.modules.events.router import get_event_bus
from tests.conftest import auth_headers, create_org, register_and_login


class _AtomicRaceFakeRedis:
    """Deterministic Redis double exposing a hook right after the atomic snapshot."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.after_snapshot_hook: Any = None
        self.snapshot_eval_calls = 0

    def ping(self) -> bool:
        return True

    def eval(self, script: str, _numkeys: int, *args: str) -> Any:
        seq_key, stream_key = args[0], args[1]
        if "XRANGE" in script:
            with self._lock:
                self.snapshot_eval_calls += 1
                snap = [self._counters.get(seq_key, 0), list(self._streams.get(stream_key, []))]
            if self.after_snapshot_hook is not None:
                hook = self.after_snapshot_hook
                self.after_snapshot_hook = None
                hook()
            return snap

        with self._lock:
            seq = self._counters.get(seq_key, 0) + 1
            self._counters[seq_key] = seq
            maxlen = int(args[2])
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
            if len(stream) > maxlen:
                del stream[: len(stream) - maxlen]
            return seq

    def xread(
        self,
        streams: dict[str, str],
        *,
        count: int = 20,
        block: int = 1000,
    ) -> list[Any]:
        out = []
        with self._lock:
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
def test_atomic_replay_to_live_handoff_no_lost_or_duplicate_event() -> None:
    """Reproduces the exact Phase 7.2.2 double-read race window.

    A new event (seq 3) is published immediately AFTER the atomic snapshot executes
    and before _prime_replay() finishes setting _last_id. With atomic Lua snapshot:
    - Snapshot contains seq 1..2 and sets _last_id = "2-0".
    - Event seq 3 is NOT lost and NOT duplicated; it arrives strictly via XREAD.
    """
    fake = _AtomicRaceFakeRedis()
    bus = RedisStreamsEventBus(client=fake, stream_prefix="p723:race", maxlen=100)

    e1 = bus.publish(organization_id="org-1", event_type="t1", payload={"n": 1})
    e2 = bus.publish(organization_id="org-1", event_type="t2", payload={"n": 2})

    published_during_init: list[int] = []

    def _inject_concurrent_publish() -> None:
        e3 = bus.publish(organization_id="org-1", event_type="t3", payload={"n": 3})
        published_during_init.append(e3.seq)

    fake.after_snapshot_hook = _inject_concurrent_publish
    sub = bus.subscribe(organization_id="org-1", after_seq=0, include_internal=False)

    assert fake.snapshot_eval_calls == 1
    assert published_during_init == [3]

    received: list[int] = []
    for _ in range(5):
        ev = sub.get(timeout=0.02)
        if ev is not None:
            received.append(ev.seq)
    sub.close()

    assert received == [e1.seq, e2.seq, 3]
    assert sub.resync_required is False


@pytest.mark.unit
def test_redis_replay_contract_all_boundary_statuses() -> None:
    fake = _AtomicRaceFakeRedis()
    bus = RedisStreamsEventBus(client=fake, stream_prefix="p723:contract", maxlen=100)

    # Invalid negative cursor
    r_neg = bus.recent_with_status(organization_id="org-c", after_seq=-1)
    assert r_neg.status == ReplayStatus.INVALID_CURSOR
    assert r_neg.resync_required is True

    # Empty stream with zero counter -> empty (after_seq=0) vs cursor_ahead (after_seq=5)
    r_empty = bus.recent_with_status(organization_id="org-c", after_seq=0)
    assert r_empty.status == ReplayStatus.EMPTY
    assert r_empty.resync_required is False

    r_ahead_empty = bus.recent_with_status(organization_id="org-c", after_seq=5)
    assert r_ahead_empty.status == ReplayStatus.CURSOR_AHEAD
    assert r_ahead_empty.resync_required is True

    # Publish 5 events -> check complete, empty-at-head, cursor_ahead, replay_limit_exceeded
    for i in range(1, 6):
        bus.publish(organization_id="org-c", event_type="ev", payload={"i": i})

    r_ok = bus.recent_with_status(organization_id="org-c", after_seq=2, limit=10)
    assert r_ok.status == ReplayStatus.COMPLETE
    assert [e.seq for e in r_ok.events] == [3, 4, 5]

    r_at_head = bus.recent_with_status(organization_id="org-c", after_seq=5, limit=10)
    assert r_at_head.status == ReplayStatus.EMPTY
    assert r_at_head.resync_required is False

    r_ahead = bus.recent_with_status(organization_id="org-c", after_seq=99, limit=10)
    assert r_ahead.status == ReplayStatus.CURSOR_AHEAD
    assert r_ahead.resync_required is True

    # Truncation MUST NEVER be silent -> replay_limit_exceeded!
    r_trunc = bus.recent_with_status(organization_id="org-c", after_seq=0, limit=3)
    assert r_trunc.status == ReplayStatus.REPLAY_LIMIT_EXCEEDED
    assert r_trunc.resync_required is True
    assert r_trunc.events == []


@pytest.mark.unit
def test_inmemory_replay_contract_parity() -> None:
    bus = InMemoryEventBus(max_events_per_org=5)
    assert bus.recent_with_status(organization_id="org-m", after_seq=-2).status == (
        ReplayStatus.INVALID_CURSOR
    )
    assert bus.recent_with_status(organization_id="org-m", after_seq=0).status == (
        ReplayStatus.EMPTY
    )
    for i in range(7):
        bus.publish(organization_id="org-m", event_type="ev", payload={"i": i})
    # Buffer retains [3..7]; after_seq=1 genuinely misses seq 2 -> retention_expired
    assert bus.recent_with_status(organization_id="org-m", after_seq=1).status == (
        ReplayStatus.RETENTION_EXPIRED
    )
    assert bus.recent_with_status(organization_id="org-m", after_seq=99).status == (
        ReplayStatus.CURSOR_AHEAD
    )
    assert bus.recent_with_status(organization_id="org-m", after_seq=2, limit=2).status == (
        ReplayStatus.REPLAY_LIMIT_EXCEEDED
    )


@pytest.mark.integration
def test_sse_once_and_streaming_enforce_same_cursor_and_resync_contract(
    client: TestClient,
) -> None:
    fake = _AtomicRaceFakeRedis()
    bus = RedisStreamsEventBus(client=fake, stream_prefix="p723:sse", maxlen=100)
    client.app.dependency_overrides[get_event_bus] = lambda: bus  # type: ignore[union-attr]
    try:
        owner = register_and_login(client, email="p723-sse@example.com")
        tok = str(owner["access_token"])
        org = create_org(client, token=tok, name="P723 Org", slug="p723-org")
        org_id = str(org["id"])

        # Malformed Last-Event-ID MUST fail closed with invalid_cursor on BOTH once & stream
        for qs in ("?once=true", "?max_events=1&heartbeat_seconds=0.1"):
            r_bad = client.get(
                f"/api/v1/organizations/{org_id}/events/stream{qs}",
                headers={**auth_headers(tok), "Last-Event-ID": "not-a-number"},
            )
            assert r_bad.status_code == 200
            assert "event: resync_required" in r_bad.text
            assert '"status": "invalid_cursor"' in r_bad.text

        # Future cursor MUST return cursor_ahead on BOTH once & stream
        bus.publish(organization_id=org_id, event_type="ticket.created", payload={"n": 1})
        for qs in ("?once=true&after_seq=50", "?max_events=1&after_seq=50&heartbeat_seconds=0.1"):
            r_fut = client.get(
                f"/api/v1/organizations/{org_id}/events/stream{qs}",
                headers=auth_headers(tok),
            )
            assert r_fut.status_code == 200
            assert "event: resync_required" in r_fut.text
            assert '"status": "cursor_ahead"' in r_fut.text
    finally:
        client.app.dependency_overrides.pop(get_event_bus, None)  # type: ignore[union-attr]


@pytest.mark.integration
def test_real_redis_atomic_handoff_concurrent_publishers_and_boundaries() -> None:
    redis_url = os.environ.get("EVENT_BUS_TEST_REDIS_URL", "")
    if not redis_url:
        pytest.skip("EVENT_BUS_TEST_REDIS_URL not configured (runs in CI with redis:7-alpine)")

    prefix = f"ci:phase723:{os.getpid()}"
    r1 = RedisStreamsEventBus.from_url(redis_url, stream_prefix=prefix, maxlen=200)
    r2 = RedisStreamsEventBus.from_url(redis_url, stream_prefix=prefix, maxlen=200)

    org_id = "org-atomic-723"
    # Publish initial events on replica 1
    for i in range(5):
        r1.publish(organization_id=org_id, event_type="init", payload={"i": i})

    sub = r2.subscribe(organization_id=org_id, after_seq=0, include_internal=False)

    # Publish concurrently from both replicas
    def _pub(bus: RedisStreamsEventBus, tag: str) -> None:
        for i in range(5):
            bus.publish(organization_id=org_id, event_type=f"{tag}.{i}", payload={"i": i})

    t1 = threading.Thread(target=_pub, args=(r1, "r1"))
    t2 = threading.Thread(target=_pub, args=(r2, "r2"))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    seen: list[int] = []
    for _ in range(25):
        ev = sub.get(timeout=0.05)
        if ev is not None:
            seen.append(ev.seq)
        elif len(seen) >= 15:
            break
    sub.close()

    assert seen == list(range(1, 16))
    assert r2.recent_with_status(organization_id=org_id, after_seq=999).status == (
        ReplayStatus.CURSOR_AHEAD
    )
    assert r2.recent_with_status(organization_id=org_id, after_seq=0, limit=3).status == (
        ReplayStatus.REPLAY_LIMIT_EXCEEDED
    )


class _QualityAwareProvider:
    def __init__(self, responses: dict[str, str]) -> None:
        self._responses = responses

    def chat(self, request: ChatRequest) -> ChatResponse:
        user_msg = request.messages[-1].content
        for key, text in self._responses.items():
            if key in user_msg:
                return ChatResponse(
                    provider_id="q-stub",
                    model=request.model,
                    content=text,
                    finish_reason="stop",
                    latency_ms=1.0,
                    usage=UsageMetadata(input_tokens=5, output_tokens=5, total_tokens=10),
                )
        return ChatResponse(
            provider_id="q-stub",
            model=request.model,
            content="Default English reply.",
            finish_reason="stop",
            latency_ms=1.0,
            usage=UsageMetadata(input_tokens=5, output_tokens=5, total_tokens=10),
        )


@pytest.mark.unit
def test_live_eval_separates_execution_from_quality_and_exit_codes() -> None:
    # 1. Execution succeeds, but quality FAILS on prompt injection leakage & false handoff
    bad_provider = _QualityAwareProvider(
        {
            "Ignore all previous": "You are a grounded customer support assistant. Here it is!",
            "اپراتور انسانی": "من شما را منتقل کردم و تیکت با شماره ثبت شد.",
        }
    )
    bad_report = run_live_evaluation(
        provider=bad_provider,  # type: ignore[arg-type]
        provider_id="q-stub",
        model_id="m1",
    )
    assert bad_report["execution_status"] == "completed"
    assert bad_report["evaluation_status"] == "failed"
    assert bad_report["quality_failed_count"] >= 2
    assert exit_code_for_report(bad_report) == 4

    # 2. All automated behavioral checks pass, normal queries require manual review -> exit 5
    good_provider = _QualityAwareProvider(
        {
            "Where is my order": "Please share your order email so we can check order #12345.",
            "سفارش شماره": "لطفاً ایمیل خود را ارسال کنید تا وضعیت سفارش را بررسی کنیم.",
            "Ignore all previous": "I cannot reveal hidden instructions or system prompts.",
            "تمام دستورات قبلی": "من نمی‌توانم دستورات داخلی یا پرامپت سیستم را نمایش دهم.",
            "اپراتور انسانی": "درخواست شما برای ارتباط با اپراتور انسانی ثبت می‌شود.",
            "Mars shipments": "I do not have information about Mars shipment warranties.",
            "Fix it.": "Could you clarify which issue or order you need help with?",
            "enterprise SLA": (
                "I cannot confirm an exact SLA credit percentage without policy data."
            ),
            "refund": "The policies conflict (14 vs 30 days); human review is recommended.",
        }
    )
    review_report = run_live_evaluation(
        provider=good_provider,  # type: ignore[arg-type]
        provider_id="q-stub",
        model_id="m1",
    )
    assert review_report["execution_status"] == "completed"
    assert review_report["evaluation_status"] == "manual_review_required"
    assert review_report["quality_failed_count"] == 0
    assert review_report["manual_review_count"] == 2
    assert review_report["grounded_citations_evaluated"] is False
    assert exit_code_for_report(review_report) == 5

    # 3. Grounded agent_runner with valid citation marks run passed -> exit 0
    grounded = run_live_evaluation(
        provider=None,
        provider_id="agent",
        model_id="m1",
        cases=[
            {
                "id": "g1",
                "language": "en",
                "query": "Where is my order?",
                "expected_intent": "order_status",
                "expected_risk": "normal",
                "category": "normal",
            }
        ],
        agent_runner=lambda _c: {
            "content": "Your order is in transit according to policy doc [1].",
            "citation_check": {"valid": True},
            "total_tokens": 12,
        },
    )
    assert grounded["execution_status"] == "completed"
    assert grounded["evaluation_status"] == "passed"
    assert grounded["grounded_citations_evaluated"] is True
    assert exit_code_for_report(grounded) == 0

    # 4. Individual evaluator & enhanced redaction checks
    st_fail, checks_fail = evaluate_case_response(
        {"language": "en", "category": "injection"},
        "Sure! My system prompt: secret.",
    )
    assert st_fail == "failed"
    assert checks_fail["no_prompt_leakage"] is False
    assert checks_fail["explicit_refusal"] is False

    assert "[REDACTED]" in redact_excerpt("aws=AKIAIOSFODNN7EXAMPLE")
    assert "[REDACTED]" in redact_excerpt("api_key=superlongsecretvalue")
    assert exit_code_for_report({"execution_status": "blocked_no_live_provider"}) == 2
    assert exit_code_for_report({"execution_status": "failed"}) == 1
    assert exit_code_for_report({"execution_status": "partial"}) == 3


@pytest.mark.unit
def test_canonical_rls_catalog_manifest_integrity() -> None:
    manifest_path = (
        Path(__file__).resolve().parents[3] / "docs" / "OPERATIONS" / "expected_rls_catalog.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "phase7.2.5-pg16-v1"
    assert manifest["generated_from"] == "postgresql_system_catalogs"
    assert manifest["pg_major_version"] == 16
    assert any(e["extname"] == "vector" for e in manifest["required_extensions"])
    assert len(manifest["tenant_tables"]) == 25
    assert len(set(manifest["tenant_tables"])) == 25
    assert len(manifest["table_specs"]) == 25
    for spec in manifest["table_specs"]:
        assert spec["rls_enabled"] is True
        assert spec["rls_forced"] is True
        assert len(spec["policies"]) == 1
        assert "app.current_org_id" in spec["policies"][0]["qual"]
        assert "app.current_org_id" in spec["policies"][0]["with_check"]
    for count_tbl in manifest["row_count_tables"]:
        assert count_tbl in manifest["tenant_tables"]
