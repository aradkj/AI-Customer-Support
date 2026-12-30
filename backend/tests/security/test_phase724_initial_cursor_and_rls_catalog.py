"""Phase 7.2.4 tests: initial cursor zero retention, per-org InMemory sequencing,
oversized cursor validation, real Redis trim tests & canonical RLS catalog reproducibility."""

import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.modules.events.bus import InMemoryEventBus, ReplayStatus
from app.modules.events.redis_bus import RedisStreamsEventBus
from app.modules.events.router import get_event_bus
from tests.conftest import auth_headers, create_org, register_and_login


class _TrimFakeRedis:
    def __init__(self) -> None:
        self._counters: dict[str, int] = {}
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = {}

    def ping(self) -> bool:
        return True

    def eval(self, script: str, _numkeys: int, *args: str) -> Any:
        seq_key, stream_key = args[0], args[1]
        if "XRANGE" in script:
            return [self._counters.get(seq_key, 0), list(self._streams.get(stream_key, []))]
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
def test_redis_initial_cursor_zero_detects_expired_retention_and_counter_inconsistency() -> None:
    fake = _TrimFakeRedis()
    bus = RedisStreamsEventBus(client=fake, stream_prefix="p724:init", maxlen=50)

    # Fresh empty stream, cursor 0 -> empty (NOT resync)
    r0 = bus.recent_with_status(organization_id="org-z", after_seq=0)
    assert r0.status == ReplayStatus.EMPTY and r0.resync_required is False

    # First event seq 1, cursor 0 -> complete
    e1 = bus.publish(organization_id="org-z", event_type="t1", payload={"i": 1})
    assert e1.seq == 1
    r1 = bus.recent_with_status(organization_id="org-z", after_seq=0)
    assert r1.status == ReplayStatus.COMPLETE and [e.seq for e in r1.events] == [1]

    # Trim so oldest retained seq > 1 (publish 55 total with maxlen=50 -> retains 6..55)
    for i in range(2, 56):
        bus.publish(organization_id="org-z", event_type="t", payload={"i": i})

    # Cursor 0 MUST return retention_expired (NEVER silently replay tail 6..55!)
    r_trimmed_zero = bus.recent_with_status(organization_id="org-z", after_seq=0)
    assert r_trimmed_zero.status == ReplayStatus.RETENTION_EXPIRED
    assert r_trimmed_zero.resync_required is True
    assert r_trimmed_zero.events == []

    sub_zero = bus.subscribe(organization_id="org-z", after_seq=0, include_internal=False)
    assert sub_zero.resync_required is True
    assert sub_zero.resync_reason == ReplayStatus.RETENTION_EXPIRED.value
    sub_zero.close()

    # Cursor immediately before oldest retained minus one (4 < 5) -> retention_expired
    assert bus.recent_with_status(organization_id="org-z", after_seq=4).status == (
        ReplayStatus.RETENTION_EXPIRED
    )
    # Cursor at oldest retained minus one (5 == 6 - 1) -> complete
    r_edge = bus.recent_with_status(organization_id="org-z", after_seq=5, limit=100)
    assert r_edge.status == ReplayStatus.COMPLETE
    assert r_edge.events[0].seq == 6

    # Missing / rewound counter behind stream -> fail closed!
    fake._counters["p724:init:org-z:seq"] = 10
    r_inconsistent = bus.recent_with_status(organization_id="org-z", after_seq=5)
    assert r_inconsistent.resync_required is True
    assert r_inconsistent.resync_reason == "counter_stream_inconsistent"


@pytest.mark.unit
def test_inmemory_per_org_sequencing_and_initial_cursor_zero_retention() -> None:
    bus = InMemoryEventBus(max_events_per_org=5)

    # Org A publishes heavily (20 events) -> buffer retains 16..20
    for i in range(20):
        ev = bus.publish(organization_id="org-a", event_type="a", payload={"i": i})
        assert ev.seq == i + 1

    # Org B starts independently at seq 1 (NO cross-org interference!)
    eb1 = bus.publish(organization_id="org-b", event_type="b", payload={"i": 1})
    assert eb1.seq == 1
    rb = bus.recent_with_status(organization_id="org-b", after_seq=0)
    assert rb.status == ReplayStatus.COMPLETE
    assert [e.seq for e in rb.events] == [1]

    # Org B cursor ahead of its OWN seq (even though Org A is at seq 20) -> cursor_ahead!
    rb_ahead = bus.recent_with_status(organization_id="org-b", after_seq=2)
    assert rb_ahead.status == ReplayStatus.CURSOR_AHEAD
    assert rb_ahead.latest_known_seq == 1

    # Org A cursor 0 MUST detect expired retention (oldest retained is 16 > 1)!
    ra_zero = bus.recent_with_status(organization_id="org-a", after_seq=0)
    assert ra_zero.status == ReplayStatus.RETENTION_EXPIRED
    assert ra_zero.resync_required is True

    sub_a = bus.subscribe(organization_id="org-a", after_seq=0)
    assert sub_a.resync_required is True
    assert sub_a.resync_reason == ReplayStatus.RETENTION_EXPIRED.value
    sub_a.close()


@pytest.mark.integration
def test_sse_oversized_last_event_id_and_initial_cursor_retention(client: TestClient) -> None:
    fake = _TrimFakeRedis()
    bus = RedisStreamsEventBus(client=fake, stream_prefix="p724:sse", maxlen=50)
    client.app.dependency_overrides[get_event_bus] = lambda: bus  # type: ignore[union-attr]
    try:
        owner = register_and_login(client, email="p724-sse@example.com")
        tok = str(owner["access_token"])
        org = create_org(client, token=tok, name="P724 Org", slug="p724-org")
        org_id = str(org["id"])

        # Oversized Last-Event-ID MUST fail closed with invalid_cursor (no 500 error)
        for bad_hdr in ("9" * 40, "-10", "9223372036854775808", "12abc"):
            for qs in ("?once=true", "?max_events=1&heartbeat_seconds=0.1"):
                r = client.get(
                    f"/api/v1/organizations/{org_id}/events/stream{qs}",
                    headers={**auth_headers(tok), "Last-Event-ID": bad_hdr},
                )
                assert r.status_code == 200
                assert '"status": "invalid_cursor"' in r.text

        # Trim stream so oldest seq > 1; initial cursor 0 MUST emit retention_expired
        for i in range(60):
            bus.publish(organization_id=org_id, event_type="ev", payload={"i": i})
        for qs in ("?once=true", "?max_events=1&heartbeat_seconds=0.1"):
            r = client.get(
                f"/api/v1/organizations/{org_id}/events/stream{qs}",
                headers=auth_headers(tok),
            )
            assert r.status_code == 200
            assert "event: resync_required" in r.text
            assert '"status": "retention_expired"' in r.text
    finally:
        client.app.dependency_overrides.pop(get_event_bus, None)  # type: ignore[union-attr]


@pytest.mark.integration
def test_real_redis_initial_cursor_zero_after_exact_xtrim() -> None:
    redis_url = os.environ.get("EVENT_BUS_TEST_REDIS_URL", "")
    if not redis_url:
        pytest.skip("EVENT_BUS_TEST_REDIS_URL not configured (runs in CI with redis:7-alpine)")

    prefix = f"ci:phase724:{os.getpid()}"
    bus = RedisStreamsEventBus.from_url(redis_url, stream_prefix=prefix, maxlen=50)
    org_a = "org-trim-a"
    org_b = "org-trim-b"

    for i in range(60):
        bus.publish(organization_id=org_a, event_type="ev", payload={"i": i})
    bus._client.xtrim(bus._stream_key(org_a), maxlen=50, approximate=False)  # noqa: SLF001

    # Org A cursor 0 MUST return retention_expired on real Redis!
    res_a = bus.recent_with_status(organization_id=org_a, after_seq=0)
    assert res_a.status == ReplayStatus.RETENTION_EXPIRED
    assert res_a.resync_required is True

    sub_a = bus.subscribe(organization_id=org_a, after_seq=0, include_internal=False)
    assert sub_a.resync_required is True
    assert sub_a.resync_reason == ReplayStatus.RETENTION_EXPIRED.value
    sub_a.close()

    # Org B is completely unaffected by heavy Org A activity
    eb = bus.publish(organization_id=org_b, event_type="ev", payload={"i": 1})
    assert eb.seq == 1
    res_b = bus.recent_with_status(organization_id=org_b, after_seq=0)
    assert res_b.status == ReplayStatus.COMPLETE
    assert [e.seq for e in res_b.events] == [1]


@pytest.mark.unit
def test_pg_catalog_generator_preserves_parentheses_and_rejects_sqlite() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(repo_root / "scripts"))
    try:
        from generate_rls_catalog import extract_pg_catalog, normalize_ws_only  # noqa: PLC0415

        # Parentheses MUST NEVER be stripped (Boolean grouping changes semantics!)
        assert normalize_ws_only("A OR (B AND C)") != normalize_ws_only("(A OR B) AND C")
        assert normalize_ws_only("A  OR\n (B AND C)") == "A OR (B AND C)"

        # SQLite URL MUST be rejected fail-closed!
        with pytest.raises(RuntimeError, match="PostgreSQL"):
            extract_pg_catalog("sqlite:///./nope.db")
    finally:
        sys.path.pop(0)


@pytest.mark.integration
def test_pg_native_catalog_extraction_on_real_postgresql() -> None:
    db_url = os.environ.get("TEST_DATABASE_URL", "")
    if not db_url.startswith("postgresql"):
        pytest.skip("PostgreSQL TEST_DATABASE_URL not configured (runs in CI on pgvector:pg16)")

    repo_root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(repo_root / "scripts"))
    try:
        from generate_rls_catalog import extract_pg_catalog  # noqa: PLC0415

        catalog = extract_pg_catalog(db_url)
    finally:
        sys.path.pop(0)

    assert catalog["generated_from"] == "postgresql_system_catalogs"
    assert catalog["pg_major_version"] == 16
    assert len(catalog["table_specs"]) == 25
    assert any(e["extname"] == "vector" for e in catalog["required_extensions"])
    orgs = next(s for s in catalog["table_specs"] if s["table"] == "organizations")
    assert orgs["rls_enabled"] is True and orgs["rls_forced"] is True
    assert len(orgs["policies"]) == 1
    assert "current_setting('app.current_org_id'" in orgs["policies"][0]["qual"]
