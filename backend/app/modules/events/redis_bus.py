"""Multi-replica Redis Streams EventBus conforming to the ``EventBus`` protocol.

Security & isolation invariants:
- Each organization writes to an isolated Redis Stream key: ``{prefix}:{org_id}``.
- ``org_id`` is validated strictly so callers cannot inject key separators or wildcards.
- Internal-only events carry ``is_internal_only="1"`` and are filtered server-side before
  being returned or pushed to unauthorized subscribers.
- Global sequence numbers are allocated atomically via Redis ``INCR``.
- Retention is bounded via ``XADD ... MAXLEN ~ <maxlen>``.
- When a subscriber's ``after_seq`` falls behind the oldest retained stream entry,
  ``resync_required=True`` (``reason="retention_expired"``) is flagged explicitly.
- Never silently downgrades to ``InMemoryEventBus`` when Redis is selected.
"""

import json
import re
import time
from typing import Any

from app.modules.events.bus import OrgEvent

_SAFE_ORG_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


def _validate_org_id(org_id: str) -> str:
    cleaned = org_id.strip()
    if not _SAFE_ORG_ID_RE.match(cleaned):
        raise ValueError("Invalid organization_id for Redis event stream namespace.")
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
        if self._after_seq > 0 and oldest_seq > self._after_seq + 1:
            self.resync_required = True
            self.resync_reason = "retention_expired"
            self.latest_known_seq = int(entries[-1][1].get("seq", oldest_seq))
            return

        replay: list[OrgEvent] = []
        for entry_id, fields in entries:
            self._last_id = str(entry_id)
            ev = self._bus._decode(fields, self.organization_id)  # noqa: SLF001
            if ev.seq > self.latest_known_seq:
                self.latest_known_seq = ev.seq
            if ev.seq > self._after_seq and (self.include_internal or not ev.is_internal_only):
                replay.append(ev)

        if len(replay) > self.max_queue_size:
            self.dropped_count += len(replay) - self.max_queue_size
            self.resync_required = True
            self.resync_reason = "queue_overflow"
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
    ) -> None:
        self._client = client
        self._prefix = stream_prefix.strip().rstrip(":")
        self._seq_key = f"{self._prefix}:seq"
        self._maxlen = max(50, int(maxlen))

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
        return cls(client=client, stream_prefix=stream_prefix, maxlen=maxlen)

    def _stream_key(self, organization_id: str) -> str:
        safe_org = _validate_org_id(organization_id)
        return f"{self._prefix}:{safe_org}"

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

    def publish(
        self,
        *,
        organization_id: str,
        event_type: str,
        payload: dict[str, Any],
        is_internal_only: bool = False,
    ) -> OrgEvent:
        safe_org = _validate_org_id(organization_id)
        seq = int(self._client.incr(self._seq_key))
        ts = time.time()
        ev = OrgEvent(
            seq=seq,
            organization_id=safe_org,
            event_type=event_type,
            payload=dict(payload),
            is_internal_only=is_internal_only,
            timestamp=ts,
        )
        self._client.xadd(
            self._stream_key(safe_org),
            {
                "seq": str(seq),
                "event_type": event_type,
                "payload": json.dumps(ev.payload),
                "is_internal_only": "1" if is_internal_only else "0",
                "timestamp": str(ts),
            },
            maxlen=self._maxlen,
            approximate=True,
        )
        return ev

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
