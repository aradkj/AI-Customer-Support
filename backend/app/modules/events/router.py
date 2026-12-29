"""Tenant-scoped authenticated streaming Server-Sent Events (SSE) endpoint.

Phase 7.2.3 replay contract:
- Both ``once=true`` and persistent SSE streaming enforce identical cursor validation,
  retention expiration detection, future-cursor detection, replay-limit detection, and
  internal-event filtering.
- Malformed ``Last-Event-ID`` headers never fail open — they emit a versioned
  ``resync_required`` control event with ``status="invalid_cursor"``.
"""

import json
import re
import time
from collections.abc import Iterator

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from app.modules.events.bus import EventBus, OrgEvent, ReplayStatus
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission, has_permission

router = APIRouter(prefix="/organizations/{org_id}/events", tags=["events"])

_NON_NEGATIVE_INT_RE = re.compile(r"^\d+$")
_MAX_CURSOR_VALUE = 9_223_372_036_854_775_807  # signed 64-bit integer max


def get_event_bus(request: Request) -> EventBus:
    """FastAPI dependency returning the active application-scoped EventBus."""
    return request.app.state.event_bus  # type: ignore[no-any-return]


def _format_sse(ev: OrgEvent) -> str:
    data = json.dumps(
        {
            "seq": ev.seq,
            "event_type": ev.event_type,
            "payload": ev.payload,
            "timestamp": ev.timestamp,
        }
    )
    return f"id: {ev.seq}\nevent: {ev.event_type}\ndata: {data}\n\n"


def _format_resync_sse(
    *,
    reason: str,
    last_delivered_seq: int,
    latest_known_seq: int,
    status: str | None = None,
) -> str:
    data = json.dumps(
        {
            "schema_version": "v1",
            "status": status or reason,
            "reason": reason,
            "last_delivered_seq": last_delivered_seq,
            "latest_known_seq": latest_known_seq,
            "recommended_action": "fetch_snapshot",
        }
    )
    return f"event: resync_required\ndata: {data}\n\n"


def _resolve_resume_cursor(after_seq: int, last_event_id: str | None) -> tuple[int, bool]:
    """Validate and resolve the effective resume cursor.

    Precedence: when both ``after_seq`` and ``Last-Event-ID`` are valid non-negative
    int64 values, resume from ``max(after_seq, last_event_id)`` so already-acknowledged
    events are not replayed. Any malformed or oversized ``Last-Event-ID`` fails closed
    with ``invalid_cursor``.
    """
    if after_seq < 0 or after_seq > _MAX_CURSOR_VALUE:
        return 0, False
    if last_event_id is not None and last_event_id.strip() != "":
        raw = last_event_id.strip()
        if len(raw) > 19 or not _NON_NEGATIVE_INT_RE.match(raw):
            return 0, False
        parsed = int(raw)
        if parsed > _MAX_CURSOR_VALUE:
            return 0, False
        return max(after_seq, parsed), True
    return after_seq, True


@router.get(
    "/stream",
    summary="Live tenant-scoped SSE event stream with Last-Event-ID replay & heartbeats",
)
def stream_org_events(
    after_seq: int = Query(default=0, ge=0),
    max_events: int | None = Query(default=None, ge=1, le=50),
    heartbeat_seconds: float = Query(default=15.0, ge=0.1, le=60.0),
    once: bool = Query(default=False),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.ORG_READ)),
    bus: EventBus = Depends(get_event_bus),
) -> StreamingResponse:
    resume_seq, cursor_valid = _resolve_resume_cursor(after_seq, last_event_id)
    include_internal = has_permission(ctx.role, Permission.TICKET_READ)
    org_id = ctx.organization.id

    def _gen() -> Iterator[str]:
        if not cursor_valid:
            yield _format_resync_sse(
                status=ReplayStatus.INVALID_CURSOR.value,
                reason=ReplayStatus.INVALID_CURSOR.value,
                last_delivered_seq=0,
                latest_known_seq=0,
            )
            return

        if once:
            if hasattr(bus, "recent_with_status"):
                replay_res = bus.recent_with_status(
                    organization_id=org_id,
                    after_seq=resume_seq,
                    include_internal=include_internal,
                )
                if replay_res.resync_required:
                    yield _format_resync_sse(
                        status=replay_res.status.value,
                        reason=replay_res.resync_reason or ReplayStatus.RETENTION_EXPIRED.value,
                        last_delivered_seq=replay_res.last_delivered_seq,
                        latest_known_seq=replay_res.latest_known_seq,
                    )
                    return
                events = replay_res.events
            else:
                events = bus.recent(
                    organization_id=org_id,
                    after_seq=resume_seq,
                    include_internal=include_internal,
                )
            if not events:
                yield ": heartbeat\n\n"
                return
            for ev in events:
                yield _format_sse(ev)
            return

        sub = bus.subscribe(
            organization_id=org_id,
            after_seq=resume_seq,
            include_internal=include_internal,
        )
        sent = 0
        last_delivered_seq = resume_seq
        last_hb = time.monotonic()
        try:
            if sub.resync_required:
                reason = sub.resync_reason or "queue_overflow"
                yield _format_resync_sse(
                    status=getattr(sub, "resync_status", ReplayStatus.RETENTION_EXPIRED).value
                    if hasattr(sub, "resync_status")
                    else reason,
                    reason=reason,
                    last_delivered_seq=last_delivered_seq,
                    latest_known_seq=sub.latest_known_seq,
                )
                return
            while True:
                if sub.resync_required:
                    reason = sub.resync_reason or "queue_overflow"
                    yield _format_resync_sse(
                        status=getattr(sub, "resync_status", ReplayStatus.RETENTION_EXPIRED).value
                        if hasattr(sub, "resync_status")
                        else reason,
                        reason=reason,
                        last_delivered_seq=last_delivered_seq,
                        latest_known_seq=sub.latest_known_seq,
                    )
                    return
                ev = sub.get(timeout=min(heartbeat_seconds, 1.0))
                if ev is not None:
                    yield _format_sse(ev)
                    last_delivered_seq = ev.seq
                    sent += 1
                    last_hb = time.monotonic()
                    if max_events is not None and sent >= max_events:
                        return
                elif time.monotonic() - last_hb >= heartbeat_seconds:
                    yield ": heartbeat\n\n"
                    last_hb = time.monotonic()
        finally:
            sub.close()

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
