"""Multi-replica Redis Streams EventBus conforming to the ``EventBus`` protocol.

Sequencing & retention model (Phase 7.2.1):
- Sequence numbers are **organization-scoped** and start at ``1`` per organization.
- Each organization has its own isolated stream key ``{prefix}:{org_id}`` and its own
  atomic sequence counter ``{prefix}:{org_id}:seq``.
- Publishing uses a server-side Redis Lua script so ``INCR`` + ``XADD ... MAXLEN ~``
  execute atomically (cannot interleave or corrupt sequence order across concurrent replicas).
- Because sequence numbers are strictly per-organization, events published by Organization B
  NEVER cause false ``retention_expired`` errors for Organization A.
- Internal-only events carry ``is_internal_only="1"`` and are filtered server-side before
  being returned or pushed to unauthorized subscribers.
- Never silently downgrades to ``InMemoryEventBus`` when Redis is selected.
"""

import json
import re
import threading
import time
from typing import Any

from app.modules.events.bus import OrgEvent

_SAFE_ORG_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_SAFE_PREFIX_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9:_-]{1,63}$")

# Atomic per-organization INCR + bounded XADD (runs inside Redis single-threaded engine).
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


class RedisEventSubscription:
    """Tenant-scoped subscription backed by Redis Streams with explicit resync signaling."""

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
        self._last_id = "0-0"
        self.include_internal = include_internal
        self.max_queue_size = max_queue_size
        self.dropped_count = 0
        self.resync_required = False
        self.resync_reason: str | None = None
        self.latest_known_seq = after_seq
        self.closed = False
        self._pending: list[OrgEvent] = []
        self._prime_replay()

    def _prime_replay(self) -> None:
        entries = self._bus._client.xrange(self._stream_key, min="-", max="+")  # noqa: SLF001
        if not entries:
            return
        first_fields = entries[0][1]
        oldest_seq = int(first_fields.get("seq", 0))
        # Valid strictly because sequence numbers are organization-scoped (contiguous per org).
        if self._after_seq > 0 and oldest_seq > self._after_seq + 1:
            self.resync_required = True
            self.resync_reason = "retention_expired"
            self.latest_known_seq = int(entries[-1][1].get("seq", oldest_seq))
            self._bus._record_retention_expiration()  # noqa: SLF001
            return

        replay: list[OrgEvent] = []
        for entry_id, fields in entries:
            self._last_id = str(entry_id)
            ev = self._bus._decode(fields, self.organization_id)  # noqa: SLF001
            if ev.seq > self.latest_known_seq:
                self.latest_known_seq = ev.seq
            if ev.seq > self._after_seq and (self.include_internal or not ev.is_internal_only):
                replay.append(ev)

        if replay:
            self._bus._record_replay(len(replay))  # noqa: SLF001
        if len(replay) > self.max_queue_size:
            self.dropped_count += len(replay) - self.max_queue_size
            self.resync_required = True
            self.resync_reason = "queue_overflow"
            self._bus._record_resync()  # noqa: SLF001
            replay = replay[-self.max_queue_size :]
        self._pending.extend(replay)

    def get(self, timeout: float = 1.0) -> OrgEvent | None:
        if self.closed:
            return None
        if self._pending:
            return self._pending.pop(0)
        block_ms = max(1, int(timeout * 1000))
        resp = self._bus._client.xread(  # noqa: SLF001
            {self._stream_key: self._last_id},
            count=20,
            block=block_ms,
        )
        if not resp:
            return None
        for _stream, entries in resp:
            for entry_id, fields in entries:
                self._last_id = str(entry_id)
                ev = self._bus._decode(fields, self.organization_id)  # noqa: SLF001
                if ev.seq > self.latest_known_seq:
                    self.latest_known_seq = ev.seq
                if ev.seq > self._after_seq and (self.include_internal or not ev.is_internal_only):
                    self._pending.append(ev)
        if len(self._pending) > self.max_queue_size:
            self.dropped_count += len(self._pending) - self.max_queue_size
            self.resync_required = True
            self.resync_reason = "queue_overflow"
            self._bus._record_resync()  # noqa: SLF001
            self._pending = self._pending[-self.max_queue_size :]
        return self._pending.pop(0) if self._pending else None

    def close(self) -> None:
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
        safe_org = _validate_org_id(organization_id)
        seq_key = self._seq_key(safe_org)
        stream_key = self._stream_key(safe_org)
        ts = time.time()
        payload_dict = dict(payload)
        payload_json = json.dumps(payload_dict)
        internal_flag = "1" if is_internal_only else "0"

        try:
            if hasattr(self._client, "eval"):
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
            else:
                seq = int(self._client.incr(seq_key))
                self._client.xadd(
                    stream_key,
                    {
                        "seq": str(seq),
                        "event_type": event_type,
                        "payload": payload_json,
                        "is_internal_only": internal_flag,
                        "timestamp": str(ts),
                    },
                    maxlen=self._maxlen,
                    approximate=True,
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

    def recent(
        self,
        *,
        organization_id: str,
        after_seq: int = 0,
        include_internal: bool = False,
        limit: int = 50,
    ) -> list[OrgEvent]:
        safe_org = _validate_org_id(organization_id)
        entries = self._client.xrange(self._stream_key(safe_org), min="-", max="+")
        out: list[OrgEvent] = []
        for _eid, fields in entries:
            ev = self._decode(fields, safe_org)
            if ev.seq > after_seq and (include_internal or not ev.is_internal_only):
                out.append(ev)
        if out:
            self._record_replay(len(out[-limit:]))
        return out[-limit:]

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
