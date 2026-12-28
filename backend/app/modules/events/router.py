"""Tenant-scoped authenticated Server-Sent Events (SSE) endpoint."""

import json
from collections.abc import Iterator

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from app.modules.events.bus import org_event_bus
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission, has_permission

router = APIRouter(prefix="/organizations/{org_id}/events", tags=["events"])


@router.get(
    "/stream",
    summary="Stream tenant-scoped operational events (SSE)",
)
def stream_org_events(
    after_seq: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.ORG_READ)),
) -> StreamingResponse:
    include_internal = has_permission(ctx.role, Permission.TICKET_READ)
    events = org_event_bus.recent(
        organization_id=ctx.organization.id,
        after_seq=after_seq,
        include_internal=include_internal,
    )

    def _gen() -> Iterator[str]:
        if not events:
            yield ": heartbeat\n\n"
            return
        for ev in events:
            data = json.dumps(
                {
                    "seq": ev.seq,
                    "event_type": ev.event_type,
                    "payload": ev.payload,
                    "timestamp": ev.timestamp,
                }
            )
            yield f"id: {ev.seq}\nevent: {ev.event_type}\ndata: {data}\n\n"

    return StreamingResponse(_gen(), media_type="text/event-stream")
