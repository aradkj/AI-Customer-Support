"""Bounded thread-safe per-organization operational event ring buffer."""

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class OrgEvent:
    seq: int
    organization_id: str
    event_type: str
    payload: dict[str, Any]
    is_internal_only: bool
    timestamp: float


class OrgEventBus:
    """In-memory bounded ring buffer strictly partitioned by organization_id."""

    def __init__(self, *, max_events_per_org: int = 200) -> None:
        self._lock = threading.Lock()
        self._max = max_events_per_org
        self._seq = 0
        self._buffers: dict[str, deque[OrgEvent]] = defaultdict(lambda: deque(maxlen=self._max))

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


org_event_bus = OrgEventBus()
