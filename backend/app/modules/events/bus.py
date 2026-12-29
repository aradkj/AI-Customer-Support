"""Protocol-based tenant-scoped event bus with bounded queues, replay & live subscriptions.

NOTE: ``InMemoryEventBus`` is process-local (single worker/replica). For multi-replica
deployments, swap in a shared transport implementation (e.g. Redis Pub/Sub or Streams)
conforming to the ``EventBus`` protocol without changing business modules.
"""

import queue
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol


class ReplayStatus(StrEnum):
    """Versioned replay contract status shared by in-memory and Redis EventBus backends."""

    COMPLETE = "complete"
    EMPTY = "empty"
    RETENTION_EXPIRED = "retention_expired"
    CURSOR_AHEAD = "cursor_ahead"
    INVALID_CURSOR = "invalid_cursor"
    REPLAY_LIMIT_EXCEEDED = "replay_limit_exceeded"


@dataclass(frozen=True)
class OrgEvent:
    seq: int
    organization_id: str
    event_type: str
    payload: dict[str, Any]
    is_internal_only: bool
    timestamp: float


@dataclass(frozen=True)
class ReplayResult:
    """Explicit replay outcome allowing callers to distinguish complete vs resync."""

    events: list[OrgEvent]
    resync_required: bool
    resync_reason: str | None
    last_delivered_seq: int
    latest_known_seq: int
    status: ReplayStatus = ReplayStatus.COMPLETE
    schema_version: str = "v1"


class EventSubscription:
    """Bounded per-subscriber queue with drop-oldest backpressure & deterministic cleanup."""

    def __init__(
        self,
        *,
        bus: "InMemoryEventBus",
        organization_id: str,
        include_internal: bool,
        max_queue_size: int = 100,
    ) -> None:
        self._bus = bus
        self.organization_id = organization_id
        self.include_internal = include_internal
        self.queue: queue.Queue[OrgEvent] = queue.Queue(maxsize=max_queue_size)
        self.dropped_count = 0
        self.resync_required = False
        self.resync_reason: str | None = None
        self.resync_status: ReplayStatus = ReplayStatus.EMPTY
        self.latest_known_seq = 0
        self.closed = False
        self._last_seq = 0
        self._push_lock = threading.Lock()

    def push(self, event: OrgEvent) -> None:
        """Enqueue event strictly non-blocking. Lock order: bus._lock -> sub._push_lock."""
        if self.closed:
            return
        if event.is_internal_only and not self.include_internal:
            return
        with self._push_lock:
            if event.seq > self.latest_known_seq:
                self.latest_known_seq = event.seq
            if event.seq <= self._last_seq:
                # Never silently swallow out-of-order / duplicate sequence anomalies.
                self.resync_required = True
                if self.resync_reason is None:
                    self.resync_reason = "sequence_gap"
                return
            try:
                self.queue.put_nowait(event)
                self._last_seq = event.seq
            except queue.Full:
                # Drop oldest event so slow consumers never cause unbounded memory growth.
                try:
                    self.queue.get_nowait()
                    self.dropped_count += 1
                    self.resync_required = True
                    self.resync_reason = "queue_overflow"
                except queue.Empty:
                    pass
                try:
                    self.queue.put_nowait(event)
                    self._last_seq = event.seq
                except queue.Full:
                    self.dropped_count += 1
                    self.resync_required = True
                    self.resync_reason = "queue_overflow"

    def get(self, timeout: float = 1.0) -> OrgEvent | None:
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._bus._unsubscribe(self)  # noqa: SLF001


class EventBus(Protocol):
    def publish(
        self,
        *,
        organization_id: str,
        event_type: str,
        payload: dict[str, Any],
        is_internal_only: bool = False,
    ) -> OrgEvent: ...

    def recent(
        self,
        *,
        organization_id: str,
        after_seq: int = 0,
        include_internal: bool = False,
        limit: int = 50,
    ) -> list[OrgEvent]: ...

    def subscribe(
        self,
        *,
        organization_id: str,
        after_seq: int = 0,
        include_internal: bool = False,
        max_queue_size: int = 100,
    ) -> EventSubscription: ...


class InMemoryEventBus:
    """Thread-safe bounded per-org ring buffer with live subscriber fan-out."""

    def __init__(self, *, max_events_per_org: int = 200) -> None:
        self._lock = threading.Lock()
        self._max = max_events_per_org
        # Per-organization contiguous sequence counters (parity with RedisStreamsEventBus).
        self._seqs: dict[str, int] = defaultdict(int)
        self._buffers: dict[str, deque[OrgEvent]] = defaultdict(lambda: deque(maxlen=self._max))
        self._subs: dict[str, list[EventSubscription]] = defaultdict(list)

    def publish(
        self,
        *,
        organization_id: str,
        event_type: str,
        payload: dict[str, Any],
        is_internal_only: bool = False,
    ) -> OrgEvent:
        """Allocate per-org sequence number and fan out atomically under ``self._lock``.

        ``sub.push()`` is strictly non-blocking (``queue.put_nowait``), so no network
        or slow I/O occurs under the lock. Lock acquisition order is always
        ``bus._lock -> sub._push_lock``, preventing deadlocks and guaranteeing
        concurrent publishers cannot deliver sequence numbers out of order.
        """
        with self._lock:
            self._seqs[organization_id] += 1
            ev = OrgEvent(
                seq=self._seqs[organization_id],
                organization_id=organization_id,
                event_type=event_type,
                payload=dict(payload),
                is_internal_only=is_internal_only,
                timestamp=time.time(),
            )
            self._buffers[organization_id].append(ev)
            for sub in self._subs.get(organization_id, ()):
                sub.push(ev)
        return ev

    def recent_with_status(
        self,
        *,
        organization_id: str,
        after_seq: int = 0,
        include_internal: bool = False,
        limit: int = 50,
    ) -> ReplayResult:
        if after_seq < 0:
            return ReplayResult(
                events=[],
                resync_required=True,
                resync_reason=ReplayStatus.INVALID_CURSOR.value,
                last_delivered_seq=0,
                latest_known_seq=0,
                status=ReplayStatus.INVALID_CURSOR,
            )
        with self._lock:
            buf = self._buffers.get(organization_id)
            org_latest = self._seqs.get(organization_id, 0)
            if not buf:
                if after_seq > org_latest:
                    return ReplayResult(
                        events=[],
                        resync_required=True,
                        resync_reason=ReplayStatus.CURSOR_AHEAD.value,
                        last_delivered_seq=after_seq,
                        latest_known_seq=org_latest,
                        status=ReplayStatus.CURSOR_AHEAD,
                    )
                if org_latest > after_seq:
                    return ReplayResult(
                        events=[],
                        resync_required=True,
                        resync_reason=ReplayStatus.RETENTION_EXPIRED.value,
                        last_delivered_seq=after_seq,
                        latest_known_seq=org_latest,
                        status=ReplayStatus.RETENTION_EXPIRED,
                    )
                return ReplayResult(
                    events=[],
                    resync_required=False,
                    resync_reason=None,
                    last_delivered_seq=after_seq,
                    latest_known_seq=org_latest,
                    status=ReplayStatus.EMPTY,
                )
            oldest_seq = buf[0].seq
            latest_seq = max(org_latest, buf[-1].seq)
            if after_seq > latest_seq:
                return ReplayResult(
                    events=[],
                    resync_required=True,
                    resync_reason=ReplayStatus.CURSOR_AHEAD.value,
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.CURSOR_AHEAD,
                )
            # Applies equally to after_seq == 0 (if oldest_seq > 1, seq 1..oldest-1 were evicted).
            if oldest_seq > after_seq + 1:
                return ReplayResult(
                    events=[],
                    resync_required=True,
                    resync_reason=ReplayStatus.RETENTION_EXPIRED.value,
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.RETENTION_EXPIRED,
                )
            items = [
                ev
                for ev in buf
                if ev.seq > after_seq and (include_internal or not ev.is_internal_only)
            ]
            if len(items) > limit:
                return ReplayResult(
                    events=[],
                    resync_required=True,
                    resync_reason=ReplayStatus.REPLAY_LIMIT_EXCEEDED.value,
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.REPLAY_LIMIT_EXCEEDED,
                )
            if not items:
                return ReplayResult(
                    events=[],
                    resync_required=False,
                    resync_reason=None,
                    last_delivered_seq=after_seq,
                    latest_known_seq=latest_seq,
                    status=ReplayStatus.EMPTY,
                )
            return ReplayResult(
                events=items,
                resync_required=False,
                resync_reason=None,
                last_delivered_seq=items[-1].seq,
                latest_known_seq=latest_seq,
                status=ReplayStatus.COMPLETE,
            )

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
    ) -> EventSubscription:
        sub = EventSubscription(
            bus=self,
            organization_id=organization_id,
            include_internal=include_internal,
            max_queue_size=max_queue_size,
        )
        # Push replay AND register subscriber atomically under self._lock so no concurrent
        # publish() can interleave a newer event ahead of older replayed events.
        with self._lock:
            if after_seq < 0:
                sub.resync_required = True
                sub.resync_reason = ReplayStatus.INVALID_CURSOR.value
                sub.resync_status = ReplayStatus.INVALID_CURSOR
                self._subs[organization_id].append(sub)
                return sub
            buf = self._buffers.get(organization_id)
            org_latest = self._seqs.get(organization_id, 0)
            if not buf:
                if after_seq > org_latest:
                    sub.resync_required = True
                    sub.resync_reason = ReplayStatus.CURSOR_AHEAD.value
                    sub.resync_status = ReplayStatus.CURSOR_AHEAD
                    sub.latest_known_seq = org_latest
                elif org_latest > after_seq:
                    sub.resync_required = True
                    sub.resync_reason = ReplayStatus.RETENTION_EXPIRED.value
                    sub.resync_status = ReplayStatus.RETENTION_EXPIRED
                    sub.latest_known_seq = org_latest
                self._subs[organization_id].append(sub)
                return sub

            oldest_seq = buf[0].seq
            latest_seq = max(org_latest, buf[-1].seq)
            sub.latest_known_seq = latest_seq
            if after_seq > latest_seq:
                sub.resync_required = True
                sub.resync_reason = ReplayStatus.CURSOR_AHEAD.value
                sub.resync_status = ReplayStatus.CURSOR_AHEAD
                self._subs[organization_id].append(sub)
                return sub
            if oldest_seq > after_seq + 1:
                sub.resync_required = True
                sub.resync_reason = ReplayStatus.RETENTION_EXPIRED.value
                sub.resync_status = ReplayStatus.RETENTION_EXPIRED
                self._subs[organization_id].append(sub)
                return sub

            replay = [
                ev
                for ev in buf
                if ev.seq > after_seq and (include_internal or not ev.is_internal_only)
            ]
            if len(replay) > max_queue_size:
                sub.dropped_count += len(replay) - max_queue_size
                sub.resync_required = True
                sub.resync_reason = ReplayStatus.REPLAY_LIMIT_EXCEEDED.value
                sub.resync_status = ReplayStatus.REPLAY_LIMIT_EXCEEDED
                sub.latest_known_seq = max(sub.latest_known_seq, latest_seq)
                self._subs[organization_id].append(sub)
                return sub
            for ev in replay:
                sub.push(ev)
            self._subs[organization_id].append(sub)
        return sub

    def _unsubscribe(self, sub: EventSubscription) -> None:
        with self._lock:
            lst = self._subs.get(sub.organization_id)
            if lst and sub in lst:
                lst.remove(sub)
                if not lst:
                    del self._subs[sub.organization_id]

    def subscriber_count(self, organization_id: str) -> int:
        with self._lock:
            return len(self._subs.get(organization_id, ()))

    def total_subscriber_count(self) -> int:
        with self._lock:
            return sum(len(lst) for lst in self._subs.values())


org_event_bus = InMemoryEventBus()
