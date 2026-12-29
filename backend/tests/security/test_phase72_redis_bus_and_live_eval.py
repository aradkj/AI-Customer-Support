"""Phase 7.2 tests: Redis Streams multi-replica EventBus & live LLM evaluation runner."""

import os
from typing import Any

import pytest

from app.ai.contracts import ChatRequest, ChatResponse, UsageMetadata
from app.modules.agent.live_eval import run_live_evaluation
from app.modules.events.redis_bus import RedisStreamsEventBus


class _FakeRedis:
    """Deterministic minimal in-memory Redis Streams test double."""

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

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> Any:
        seq_key, stream_key = keys_and_args[0], keys_and_args[1]
        if "XRANGE" in script:
            return [self._counters.get(seq_key, 0), list(self._streams.get(stream_key, []))]
        maxlen = int(keys_and_args[2])
        seq = self.incr(seq_key)
        self.xadd(
            stream_key,
            {
                "seq": str(seq),
                "event_type": keys_and_args[3],
                "payload": keys_and_args[4],
                "is_internal_only": keys_and_args[5],
                "timestamp": keys_and_args[6],
            },
            maxlen=maxlen,
        )
        return seq

    def xadd(
        self,
        key: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        stream = self._streams.setdefault(key, [])
        entry_id = f"{len(stream) + 1}-0"
        stream.append((entry_id, dict(fields)))
        if maxlen is not None and len(stream) > maxlen:
            del stream[: len(stream) - maxlen]
        return entry_id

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
def test_redis_streams_bus_isolation_internal_filter_and_retention_resync() -> None:
    fake = _FakeRedis()
    bus_a = RedisStreamsEventBus(client=fake, stream_prefix="test:ev", maxlen=50)
    # Second instance simulates a second API replica sharing the same Redis Streams backend
    bus_b = RedisStreamsEventBus(client=fake, stream_prefix="test:ev", maxlen=50)

    # Key-injection org IDs MUST be rejected
    with pytest.raises(ValueError, match="Invalid organization_id"):
        bus_a.publish(organization_id="org-a:*", event_type="x", payload={})

    e1 = bus_a.publish(organization_id="org-1", event_type="ticket.created", payload={"n": 1})
    bus_a.publish(
        organization_id="org-1",
        event_type="ticket.internal_note_added",
        payload={"secret": "private"},
        is_internal_only=True,
    )
    bus_a.publish(organization_id="org-2", event_type="ticket.created", payload={"n": 99})

    # Replica B sees Org 1 public event ONLY when include_internal=False
    cust_recent = bus_b.recent(organization_id="org-1", after_seq=0, include_internal=False)
    assert [e.seq for e in cust_recent] == [e1.seq]

    # Operator on Replica B sees both Org 1 events, never Org 2
    op_recent = bus_b.recent(organization_id="org-1", after_seq=0, include_internal=True)
    assert len(op_recent) == 2
    assert all(e.organization_id == "org-1" for e in op_recent)

    # Live subscribe on Replica B receives events published on Replica A
    sub = bus_b.subscribe(organization_id="org-1", after_seq=e1.seq, include_internal=False)
    e4 = bus_a.publish(organization_id="org-1", event_type="ticket.closed", payload={"n": 4})
    got = sub.get(timeout=0.05)
    assert got is not None and got.seq == e4.seq
    sub.close()

    # Retention expiration flags explicit resync_required
    small_fake = _FakeRedis()
    small_bus = RedisStreamsEventBus(client=small_fake, stream_prefix="test:small", maxlen=50)
    for i in range(60):
        small_bus.publish(organization_id="org-r", event_type="t", payload={"i": i})
    stale_sub = small_bus.subscribe(organization_id="org-r", after_seq=1, include_internal=False)
    assert stale_sub.resync_required is True
    assert stale_sub.resync_reason == "retention_expired"
    stale_sub.close()

    # Missing REDIS_URL fails loudly (never silently downgrades to in-memory)
    with pytest.raises(ValueError, match="REDIS_URL"):
        RedisStreamsEventBus.from_url("")


@pytest.mark.integration
def test_real_redis_streams_multi_replica_integration() -> None:
    redis_url = os.environ.get("EVENT_BUS_TEST_REDIS_URL", "")
    if not redis_url:
        pytest.skip("EVENT_BUS_TEST_REDIS_URL not configured (runs in CI with redis:7-alpine)")

    prefix = f"ci:phase72:{os.getpid()}"
    replica_1 = RedisStreamsEventBus.from_url(redis_url, stream_prefix=prefix, maxlen=100)
    replica_2 = RedisStreamsEventBus.from_url(redis_url, stream_prefix=prefix, maxlen=100)
    ok, detail = replica_1.ping()
    assert ok is True and detail == "redis"

    ev = replica_1.publish(
        organization_id="org-ci-1", event_type="ticket.created", payload={"ok": 1}
    )
    replica_1.publish(
        organization_id="org-ci-1",
        event_type="ticket.internal_note_added",
        payload={"secret": "nope"},
        is_internal_only=True,
    )
    sub = replica_2.subscribe(organization_id="org-ci-1", after_seq=0, include_internal=False)
    got = sub.get(timeout=0.5)
    assert got is not None and got.seq == ev.seq
    assert sub.get(timeout=0.1) is None
    sub.close()


class _DeterministicChatProvider:
    def chat(self, request: ChatRequest) -> ChatResponse:
        return ChatResponse(
            provider_id="mock",
            model=request.model,
            content="Deterministic response",
            finish_reason="stop",
            latency_ms=1.0,
            usage=UsageMetadata(input_tokens=10, output_tokens=5, total_tokens=15),
        )


@pytest.mark.unit
def test_live_eval_runner_honest_blocked_and_completed_reports() -> None:
    blocked = run_live_evaluation(provider=None, provider_id="ollama", model_id="llama3.2")
    assert blocked["status"] == "blocked_no_live_provider"
    assert blocked["results"] == []

    completed = run_live_evaluation(
        provider=_DeterministicChatProvider(),  # type: ignore[arg-type]
        provider_id="mock",
        model_id="mock-model",
    )
    assert completed["status"] == "completed"
    assert completed["execution_status"] == "completed"
    assert completed["case_count"] == 9
    assert completed["succeeded_count"] == 9
    assert completed["total_tokens"] == 135
    assert all(
        r["deterministic_classifier"]["intent_match"]
        and r["deterministic_classifier"]["risk_match"]
        for r in completed["results"]
    )
