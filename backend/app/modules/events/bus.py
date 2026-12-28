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
from typing import Any, Protocol


@dataclass(frozen=True)
class OrgEvent:
    seq: int
    organization_id: str
    event_type: str
    payload: dict[str, Any]
    is_internal_only: bool
    timestamp: float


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
        self.closed = False

    def push(self, event: OrgEvent) -> None:
        if self.closed:
            return
        if event.is_internal_only and not self.include_internal:
            return
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            # Drop oldest event so slow consumers never cause unbounded memory growth.
            try:
                self.queue.get_nowait()
                self.dropped_count += 1
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(event)
            except queue.Full:
                self.dropped_count += 1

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
        self._seq = 0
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
        with self._lock:
            self._seq += 1
            ev = OrgEvent(
                seq=self._seq,
                organization_id=organization_id,
                event_type=event_type,
                payload=dict(payload),
                is_internal_only=is_internal_only,
                timestamp=time.time(),
            )
            self._buffers[organization_id].append(ev)
            subs = list(self._subs.get(organization_id, ()))
        for sub in subs:
            sub.push(ev)
        return ev

    def recent(
        self,
        *,
        organization_id: str,
        after_seq: int = 0,
        include_internal: bool = False,
        limit: int = 50,
    ) -> list[OrgEvent]:
        with self._lock:
            buf = self._buffers.get(organization_id)
            if not buf:
                return []
            items = [
                ev
                for ev in buf
                if ev.seq > after_seq and (include_internal or not ev.is_internal_only)
            ]
            return items[-limit:]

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
        with self._lock:
            replay = [
                ev
                for ev in self._buffers.get(organization_id, ())
                if ev.seq > after_seq and (include_internal or not ev.is_internal_only)
            ]
            self._subs[organization_id].append(sub)
        for ev in replay[-max_queue_size:]:
            sub.push(ev)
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


org_event_bus = InMemoryEventBus()
