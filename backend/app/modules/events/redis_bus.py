"""Multi-replica Redis Streams EventBus conforming to the ``EventBus`` protocol.

Sequencing, atomic replay-to-live handoff & retention model (Phase 7.2.3):
- Sequence numbers are **organization-scoped** and contiguous per org (starting at ``1``).
- Each organization has its own isolated stream key ``{prefix}:{org_id}`` and atomic
  counter ``{prefix}:{org_id}:seq``.
- Publishing strictly requires Redis ``EVAL`` (Lua script ``_PUBLISH_LUA``) so
  ``INCR`` + ``XADD ... MAXLEN ~`` execute atomically — no non-atomic fallback exists.
- Replay snapshots strictly execute via Redis ``EVAL`` (Lua script ``_REPLAY_SNAPSHOT_LUA``),
  reading the sequence counter and stream entries at ONE consistent Redis execution boundary.
  ``RedisEventSubscription._prime_replay()`` extracts BOTH the replay events AND the live
  ``XREAD`` cursor (``_last_id``) from that single atomic snapshot — eliminating the
  double-read race where events published between snapshot and cursor registration were lost.
- Replay contract statuses (``ReplayStatus``):
  ``complete``, ``empty``, ``retention_expired``, ``cursor_ahead``, ``invalid_cursor``,
  ``replay_limit_exceeded``. Truncation is NEVER silent.
- Active subscriptions verify sequence continuity across ALL events (including internal-only
  events filtered from customer view, which advance ``_last_seen_seq`` without false gaps).
"""

import json
import re
import threading
import time
from typing import Any

from app.modules.events.bus import OrgEvent, ReplayResult, ReplayStatus

_SAFE_ORG_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_SAFE_PREFIX_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9:_-]{1,63}$")

_PUBLISH_LUA = """
local seq = redis.call('INCR', KEYS[1])
redis.call('XADD', KEYS[2], 'MAXLEN', '~', ARGV[1], '*',
    'seq', tostring(seq),
    'event_type', ARGV[2],
    'payload', ARGV[3],
    'is_internal_only', ARGV[4],
    'timestamp', ARGV[5]
)
return seq
"""

_REPLAY_SNAPSHOT_LUA = """
local counter_raw = redis.call('GET', KEYS[1])
local counter_seq = tonumber(counter_raw) or 0
local entries = redis.call('XRANGE', KEYS[2], '-', '+')
return {counter_seq, entries}
"""


def _validate_org_id(org_id: str) -> str:
    cleaned = org_id.strip()
    if not _SAFE_ORG_ID_RE.match(cleaned):
        raise ValueError("Invalid organization_id for Redis event stream namespace.")
    return cleaned


def _validate_prefix(prefix: str) -> str:
    cleaned = prefix.strip().rstrip(":")
    if not _SAFE_PREFIX_RE.match(cleaned):
        raise ValueError("Invalid event_bus_stream_prefix format.")
    return cleaned


def _normalize_lua_entries(raw_entries: Any) -> list[tuple[str, dict[str, str]]]:
    """Normalize Redis Lua XRANGE response into ``[(entry_id, {field: value}), ...]``.

    Real Redis returns ``[[id, [k1, v1, k2, v2, ...]], ...]`` (with str or bytes depending
    on ``decode_responses``); Python test doubles may return ``[(id, {k: v}), ...]``.
    """
    normalized: list[tuple[str, dict[str, str]]] = []
    for item in raw_entries or []:
        eid_raw, fields_raw = item[0], item[1]
        eid = eid_raw.decode() if isinstance(eid_raw, bytes) else str(eid_raw)
        if isinstance(fields_raw, dict):
            fields = {
                (k.decode() if isinstance(k, bytes) else str(k)): (
                    v.decode() if isinstance(v, bytes) else str(v)
                )
                for k, v in fields_raw.items()
            }
        else:
            fields = {}
            for i in range(0, len(fields_raw), 2):
                k = fields_raw[i]
                v = fields_raw[i + 1]
                ks = k.decode() if isinstance(k, bytes) else str(k)
                vs = v.decode() if isinstance(v, bytes) else str(v)
                fields[ks] = vs
        normalized.append((eid, fields))
    return normalized


class RedisEventSubscription:
    """Tenant-scoped subscription backed by Redis Streams with atomic replay-to-live handoff."""

    def __init__(
        self,
        *,
        bus: "RedisStreamsEventBus",
        organization_id: str,
        after_seq: int,
        include_internal: bool,
        max_queue_size: int = 100,
    ) -> None:
        self._bus = bus
        self.organization_id = _validate_org_id(organization_id)
        self._stream_key = bus._stream_key(self.organization_id)  # noqa: SLF001
        self._after_seq = after_seq
        self._last_seen_seq = max(0, after_seq)
        self._last_id = "0-0"
        self.include_internal = include_internal
        self.max_queue_size = max_queue_size
        self.dropped_count = 0
        self.resync_required = False
        self.resync_reason: str | None = None
        self.resync_status: ReplayStatus = ReplayStatus.EMPTY
        self.latest_known_seq = max(0, after_seq)
        self.closed = False
        self._pending: list[OrgEvent] = []
        self._state_lock = threading.Lock()
        self._prime_replay()

    def _prime_replay(self) -> None:
        """Establish replay events and live XREAD cursor from ONE atomic Lua snapshot."""
        result, last_entry_id, last_stream_seq = self._bus._snapshot_replay(  # noqa: SLF001
            organization_id=self.organization_id,
            after_seq=self._after_seq,
            include_internal=self.include_internal,
            limit=self.max_queue_size,
        )
        with self._state_lock:
            self._last_id = last_entry_id
            if last_stream_seq > 0:
                self._last_seen_seq = max(self._last_seen_seq, last_stream_seq)
            if result.latest_known_seq > self.latest_known_seq:
                self.latest_known_seq = result.latest_known_seq
            self.resync_status = result.status

            if result.resync_required:
                self.resync_required = True
                self.resync_reason = result.resync_reason
                self._bus._record_resync()  # noqa: SLF001
                return

            self._pending.extend(result.events)

    def get(self, timeout: float = 1.0) -> OrgEvent | None:
        with self._state_lock:
            if self.closed or self.resync_required:
                return None
            if self._pending:
                return self._pending.pop(0)
            read_after_id = self._last_id

        block_ms = max(1, int(timeout * 1000))
        resp = self._bus._client.xread(  # noqa: SLF001
            {self._stream_key: read_after_id},
            count=20,
            block=block_ms,
        )
        if not resp:
            return None

        with self._state_lock:
            if self.closed or self.resync_required:
                return None
            for _stream, entries in resp:
                for entry_id, fields in entries:
                    self._last_id = str(entry_id)
                    ev = self._bus._decode(fields, self.organization_id)  # noqa: SLF001
                    if ev.seq > self.latest_known_seq:
                        self.latest_known_seq = ev.seq
                    # Continuity check covers ALL events (including internal-only ones).
                    if self._last_seen_seq > 0 and ev.seq > self._last_seen_seq + 1:
                        self.resync_required = True
                        self.resync_reason = ReplayStatus.RETENTION_EXPIRED.value
                        self.resync_status = ReplayStatus.RETENTION_EXPIRED
                        self._bus._record_retention_expiration()  # noqa: SLF001
                        self._pending.clear()
                        return None
                    if ev.seq <= self._last_seen_seq:
                        continue
                    self._last_seen_seq = ev.seq
                    if ev.seq > self._after_seq and (
                        self.include_internal or not ev.is_internal_only
                    ):
                        self._pending.append(ev)
            if len(self._pending) > self.max_queue_size:
                self.dropped_count += len(self._pending) - self.max_queue_size
                self.resync_required = True
                self.resync_reason = "queue_overflow"
                self.resync_status = ReplayStatus.REPLAY_LIMIT_EXCEEDED
                self._bus._record_resync()  # noqa: SLF001
                self._pending.clear()
                return None
            return self._pending.pop(0) if self._pending else None

    def close(self) -> None:
        with self._state_lock:
            self.closed = True
            self._pending.clear()


class RedisStreamsEventBus:
    """Multi-replica Redis Streams implementation of the ``EventBus`` protocol."""

    def __init__(
        self,
        *,
        client: Any,
        stream_prefix: str = "support:events",
        maxlen: int = 1000,
        owns_client: bool = False,
    ) -> None:
        self._client = client
        self._prefix = _validate_prefix(stream_prefix)
        self._maxlen = max(50, int(maxlen))
        self._owns_client = owns_client
        self._metrics_lock = threading.Lock()
        self._publish_failures = 0
        self._replay_count = 0
        self._retention_expirations = 0
        self._resync_events = 0

    @classmethod
    def from_url(
        cls,
        redis_url: str,
        *,
        stream_prefix: str = "support:events",
        maxlen: int = 1000,
    ) -> "RedisStreamsEventBus":
        if not redis_url:
            raise ValueError("REDIS_URL must be set when EVENT_BUS_BACKEND=redis.")
        import redis  # optional dependency

        client = redis.Redis.from_url(redis_url, decode_responses=True)
        client.ping()
        return cls(client=client, stream_prefix=stream_prefix, maxlen=maxlen, owns_client=True)

    def _stream_key(self, organization_id: str) -> str:
        safe_org = _validate_org_id(organization_id)
        return f"{self._prefix}:{safe_org}"

    def _seq_key(self, organization_id: str) -> str:
        safe_org = _validate_org_id(organization_id)
        return f"{self._prefix}:{safe_org}:seq"

    def _record_replay(self, count: int) -> None:
        with self._metrics_lock:
            self._replay_count += count

    def _record_retention_expiration(self) -> None:
        with self._metrics_lock:
            self._retention_expirations += 1
            self._resync_events += 1

    def _record_resync(self) -> None:
        with self._metrics_lock:
            self._resync_events += 1

    def metrics_snapshot(self) -> dict[str, int]:
        with self._metrics_lock:
            return {
                "publish_failures": self._publish_failures,
                "replay_count": self._replay_count,
                "retention_expirations": self._retention_expirations,
                "resync_events": self._resync_events,
            }

    @staticmethod
    def _decode(fields: dict[str, Any], organization_id: str) -> OrgEvent:
        return OrgEvent(
            seq=int(fields["seq"]),
            organization_id=organization_id,
            event_type=str(fields["event_type"]),
            payload=json.loads(str(fields["payload"])),
            is_internal_only=str(fields.get("is_internal_only", "0")) == "1",
            timestamp=float(fields["timestamp"]),
        )

    def ping(self) -> tuple[bool, str]:
        try:
            self._client.ping()
            return True, "redis"
        except Exception as exc:
            return False, f"redis_unavailable:{type(exc).__name__}"

    def close(self) -> None:
        if self._owns_client and hasattr(self._client, "close"):
            self._client.close()

    def publish(
        self,
        *,
        organization_id: str,
        event_type: str,
        payload: dict[str, Any],
        is_internal_only: bool = False,
    ) -> OrgEvent:
        if not hasattr(self._client, "eval"):
            raise RuntimeError(
                "Redis client must support EVAL for atomic per-organization INCR+XADD publishing."
            )
        safe_org = _validate_org_id(organization_id)
        seq_key = self._seq_key(safe_org)
        stream_key = self._stream_key(safe_org)
        ts = time.time()
        payload_dict = dict(payload)
        payload_json = json.dumps(payload_dict)
        internal_flag = "1" if is_internal_only else "0"

        try:
            seq = int(
                self._client.eval(
                    _PUBLISH_LUA,
                    2,
                    seq_key,
                    stream_key,
                    str(self._maxlen),
                    event_type,
                    payload_json,
                    internal_flag,
                    str(ts),
                )
            )
        except Exception:
            with self._metrics_lock:
                self._publish_failures += 1
            raise

        return OrgEvent(
            seq=seq,
            organization_id=safe_org,
            event_type=event_type,
            payload=payload_dict,
            is_internal_only=is_internal_only,
            timestamp=ts,
        )

    def _snapshot_replay(
        self,
        *,
        organization_id: str,
        after_seq: int,
        include_internal: bool,
        limit: int,
    ) -> tuple[ReplayResult, str, int]:
        """Execute ONE atomic Lua snapshot returning ``(ReplayResult, last_entry_id, last_seq)``."""
        if not hasattr(self._client, "eval"):
            raise RuntimeError(
                "Redis client must support EVAL for atomic replay-to-live snapshot handoff."
            )
        safe_org = _validate_org_id(organization_id)

        if after_seq < 0:
            self._record_resync()
            return (
                ReplayResult(
                    events=[],
                    resync_required=True,
                    resync_reason=ReplayStatus.INVALID_CURSOR.value,
                    last_delivered_seq=0,
                    latest_known_seq=0,
                    status=ReplayStatus.INVALID_CURSOR,
                ),
                "0-0",
                0,
            )

        raw = self._client.eval(
            _REPLAY_SNAPSHOT_LUA,
            2,
            self._seq_key(safe_org),
            self._stream_key(safe_org),
        )
        counter_seq = int(raw[0]) if raw and raw[0] is not None else 0
        entries = _normalize_lua_entries(raw[1] if raw and len(raw) > 1 else [])

        if not entries:
            if after_seq > counter_seq:
                self._record_resync()
                return (
                    ReplayResult(
                        events=[],
                        resync_required=True,
                        resync_reason=ReplayStatus.CURSOR_AHEAD.value,
                        last_delivered_seq=after_seq,
                        latest_known_seq=counter_seq,
                        status=ReplayStatus.CURSOR_AHEAD,
                    ),
                    "0-0",
                    counter_seq,
                )
            if counter_seq > after_seq:
                self._record_retention_expiration()
                return (
                    ReplayResult(
                        events=[],
                        resync_required=True,
                        resync_reason=ReplayStatus.RETENTION_EXPIRED.value,
                        last_delivered_seq=after_seq,
                        latest_known_seq=counter_seq,
                        status=ReplayStatus.RETENTION_EXPIRED,
                    ),
                    "0-0",
                    counter_seq,
                )
            return (
                ReplayResult(
                    events=[],
                    resync_required=False,
                    resync_reason=None,
                    last_delivered_seq=after_seq,
                    latest_known_seq=counter_seq,
                    status=ReplayStatus.EMPTY,
                ),
                "0-0",
                counter_seq,
            )

        last_entry_id = entries[-1][0]
        oldest_seq = int(entries[0][1].get("seq", 0))
        last_stream_seq = int(entries[-1][1].get("seq", oldest_seq))
        latest_seq = max(counter_seq, last_stream_seq)

        # Fail closed on counter/stream inconsistency (missing or rewound counter).
        if counter_seq < last_stream_seq:
            self._record_retention_expiration()
            return (
                ReplayResult(
                    events=[],
                    resync_required=True,
                    resync_reason="counter_stream_inconsistent",
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.RETENTION_EXPIRED,
                ),
                last_entry_id,
                last_stream_seq,
            )

        if after_seq > latest_seq:
            self._record_resync()
            return (
                ReplayResult(
                    events=[],
                    resync_required=True,
                    resync_reason=ReplayStatus.CURSOR_AHEAD.value,
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.CURSOR_AHEAD,
                ),
                last_entry_id,
                last_stream_seq,
            )

        # Applies to after_seq == 0 as well: if oldest_seq > 1, seq 1..oldest-1 were trimmed.
        if oldest_seq > after_seq + 1:
            self._record_retention_expiration()
            return (
                ReplayResult(
                    events=[],
                    resync_required=True,
                    resync_reason=ReplayStatus.RETENTION_EXPIRED.value,
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.RETENTION_EXPIRED,
                ),
                last_entry_id,
                last_stream_seq,
            )

        out: list[OrgEvent] = []
        for _eid, fields in entries:
            ev = self._decode(fields, safe_org)
            if ev.seq > after_seq and (include_internal or not ev.is_internal_only):
                out.append(ev)

        if len(out) > limit:
            self._record_resync()
            return (
                ReplayResult(
                    events=[],
                    resync_required=True,
                    resync_reason=ReplayStatus.REPLAY_LIMIT_EXCEEDED.value,
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.REPLAY_LIMIT_EXCEEDED,
                ),
                last_entry_id,
                last_stream_seq,
            )

        if not out:
            return (
                ReplayResult(
                    events=[],
                    resync_required=False,
                    resync_reason=None,
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.EMPTY,
                ),
                last_entry_id,
                last_stream_seq,
            )

        self._record_replay(len(out))
        return (
            ReplayResult(
                events=out,
                resync_required=False,
                resync_reason=None,
                last_delivered_seq=out[-1].seq,
                latest_known_seq=latest_seq,
                status=ReplayStatus.COMPLETE,
            ),
            last_entry_id,
            last_stream_seq,
        )

    def recent_with_status(
        self,
        *,
        organization_id: str,
        after_seq: int = 0,
        include_internal: bool = False,
        limit: int = 50,
    ) -> ReplayResult:
        """Return replay events along with explicit versioned replay status (never truncates)."""
        result, _last_id, _last_seq = self._snapshot_replay(
            organization_id=organization_id,
            after_seq=after_seq,
            include_internal=include_internal,
            limit=limit,
        )
        return result

    def recent(
        self,
        *,
        organization_id: str,
        after_seq: int = 0,
        include_internal: bool = False,
        limit: int = 50,
    ) -> list[OrgEvent]:
        return self.recent_with_status(
            organization_id=organization_id,
            after_seq=after_seq,
            include_internal=include_internal,
            limit=limit,
        ).events

    def subscribe(
        self,
        *,
        organization_id: str,
        after_seq: int = 0,
        include_internal: bool = False,
        max_queue_size: int = 100,
    ) -> RedisEventSubscription:
        return RedisEventSubscription(
            bus=self,
            organization_id=organization_id,
            after_seq=after_seq,
            include_internal=include_internal,
            max_queue_size=max_queue_size,
        )
