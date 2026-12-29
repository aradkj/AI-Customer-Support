"""Phase 7.1 tests: concurrent SSE fan-out order, resync control event & gzip-bomb safety."""

import concurrent.futures
import gzip
import json
import threading
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.events.bus import InMemoryEventBus, OrgEvent, org_event_bus
from app.modules.integrations.security import generate_webhook_secret
from app.modules.integrations.service import IntegrationService
from tests.conftest import auth_headers, create_org, register_and_login


class _TrackingRawStream(httpx.SyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks
        self.chunks_yielded = 0
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        for c in self._chunks:
            self.chunks_yielded += 1
            yield c

    def close(self) -> None:
        self.closed = True


@pytest.mark.unit
def test_concurrent_multi_publisher_fanout_preserves_strict_order() -> None:
    """3 concurrent publishers x 2 subscribers across 25 rounds: zero out-of-order/dups/loss."""
    for _round in range(25):
        bus = InMemoryEventBus(max_events_per_org=500)
        sub1 = bus.subscribe(organization_id="org-m", after_seq=0, max_queue_size=500)
        sub2 = bus.subscribe(organization_id="org-m", after_seq=0, max_queue_size=500)
        barrier = threading.Barrier(3)

        def publish_batch(
            worker_idx: int,
            b: threading.Barrier = barrier,
            ev_bus: InMemoryEventBus = bus,
        ) -> list[int]:
            b.wait()
            out: list[int] = []
            for k in range(20):
                ev = ev_bus.publish(
                    organization_id="org-m",
                    event_type="ticket.updated",
                    payload={"w": worker_idx, "k": k},
                )
                out.append(ev.seq)
            return out

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(publish_batch, i) for i in range(3)]
            allocated = sorted(seq for f in futs for seq in f.result())

        for sub in (sub1, sub2):
            received: list[int] = []
            while True:
                ev = sub.get(timeout=0.05)
                if ev is None:
                    break
                received.append(ev.seq)
            sub.close()
            assert received == allocated
            assert sub.resync_required is False
            assert sub.dropped_count == 0
        assert bus.subscriber_count("org-m") == 0


@pytest.mark.unit
def test_sequence_gap_sets_resync_required_instead_of_silent_drop() -> None:
    bus = InMemoryEventBus(max_events_per_org=50)
    sub = bus.subscribe(organization_id="org-g", after_seq=0, max_queue_size=10)
    sub.push(OrgEvent(5, "org-g", "t", {}, False, 1.0))
    assert sub.resync_required is False
    # Out-of-order / duplicate sequence MUST trigger explicit resync_required
    sub.push(OrgEvent(4, "org-g", "t", {}, False, 2.0))
    assert sub.resync_required is True
    assert sub.resync_reason == "sequence_gap"
    sub.close()


@pytest.mark.integration
def test_sse_endpoint_emits_resync_required_control_event_on_replay_overflow(
    client: TestClient,
) -> None:
    owner = register_and_login(client, email="p71-sse@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P71 SSE Org", slug="p71-sse-org")
    org_id = str(org["id"])

    # Push >100 events (exceeding default subscriber queue of 100)
    for i in range(120):
        org_event_bus.publish(
            organization_id=org_id,
            event_type="ticket.updated",
            payload={"idx": i},
        )

    res = client.get(
        f"/api/v1/organizations/{org_id}/events/stream?after_seq=0",
        headers=auth_headers(tok),
    )
    assert res.status_code == 200
    body = res.text
    assert "event: resync_required" in body
    data_line = [ln for ln in body.splitlines() if ln.startswith("data: ")][0]
    payload = json.loads(data_line.removeprefix("data: "))
    assert payload["schema_version"] == "v1"
    assert payload["status"] == "replay_limit_exceeded"
    assert payload["reason"] == "replay_limit_exceeded"
    assert payload["recommended_action"] == "fetch_snapshot"
    assert payload["latest_known_seq"] >= payload["last_delivered_seq"]
    # Subscription must be closed cleanly after emitting resync control event
    assert org_event_bus.subscriber_count(org_id) == 0


@pytest.mark.integration
def test_outbound_webhook_sends_identity_and_rejects_gzip_bomb_without_decompressing(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="p71-gzip@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P71 Gzip Org", slug="p71-gzip-org")
    org_id = str(org["id"])

    res = client.post(
        f"/api/v1/organizations/{org_id}/integrations",
        headers=auth_headers(tok),
        json={
            "provider_type": "webhook",
            "name": "Decompress Guard Hook",
            "endpoint_url": "https://93.184.216.34/hook",
            "signing_secret": generate_webhook_secret(),
            "subscribed_events": ["ticket.created"],
        },
    )
    assert res.status_code == 201
    wh_id = str(res.json()["id"])
    svc = IntegrationService()
    seen_accept_encoding: list[str] = []

    # 1. Tiny gzip bomb expanding to 2 MiB MUST be rejected before reading/decompressing any bytes
    compressed_bomb = gzip.compress(b"A" * (2 * 1024 * 1024))
    bomb_stream = _TrackingRawStream([compressed_bomb])

    def gzip_handler(req: httpx.Request) -> httpx.Response:
        seen_accept_encoding.append(req.headers.get("Accept-Encoding", ""))
        return httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"},
            stream=bomb_stream,
        )

    d_gz = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"id": "gz-1"},
        idempotency_key="p71-gz-1",
        http_client=httpx.Client(transport=httpx.MockTransport(gzip_handler)),
        resolve_dns=False,
    )
    assert seen_accept_encoding == ["identity"]
    assert d_gz.status == "failed"
    assert "unsupported_content_encoding (gzip)" in (d_gz.last_error or "")
    assert bomb_stream.chunks_yielded == 0
    assert bomb_stream.closed is True

    # 2. Unsupported brotli encoding rejected before reading any bytes
    br_stream = _TrackingRawStream([b"\x1b\x00\x00"])
    d_br = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"id": "br-1"},
        idempotency_key="p71-br-1",
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200, headers={"Content-Encoding": "br"}, stream=br_stream
                )
            )
        ),
        resolve_dns=False,
    )
    assert d_br.status == "failed"
    assert "unsupported_content_encoding (br)" in (d_br.last_error or "")
    assert br_stream.chunks_yielded == 0
    assert br_stream.closed is True

    # 3. Normal identity-encoded response succeeds
    id_stream = _TrackingRawStream([b'{"ok":true}'])
    d_id = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"id": "id-1"},
        idempotency_key="p71-id-1",
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200, headers={"Content-Encoding": "identity"}, stream=id_stream
                )
            )
        ),
        resolve_dns=False,
    )
    assert d_id.status == "delivered"
    assert id_stream.closed is True
