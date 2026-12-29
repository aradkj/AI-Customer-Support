"""Phase 7 tests: SSE replay ordering race, bounded outbound responses & security headers."""

import concurrent.futures
import threading
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.events.bus import InMemoryEventBus
from app.modules.integrations.security import generate_webhook_secret
from app.modules.integrations.service import IntegrationService
from tests.conftest import auth_headers, create_org, register_and_login


class _ChunkedByteStream(httpx.SyncByteStream):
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
def test_sse_replay_ordering_race_remains_strictly_monotonic() -> None:
    """Barrier-synchronized concurrent publish() during subscribe() MUST preserve seq order."""
    for _round in range(25):
        bus = InMemoryEventBus(max_events_per_org=200)
        for i in range(10):
            bus.publish(organization_id="org-1", event_type="ticket.updated", payload={"i": i})

        barrier = threading.Barrier(2)

        def subscriber(
            b: threading.Barrier = barrier, ev_bus: InMemoryEventBus = bus
        ) -> list[int]:
            b.wait()
            sub = ev_bus.subscribe(
                organization_id="org-1", after_seq=0, include_internal=False, max_queue_size=200
            )
            seqs: list[int] = []
            while True:
                ev = sub.get(timeout=0.05)
                if ev is None:
                    break
                seqs.append(ev.seq)
            sub.close()
            return seqs

        def publisher(b: threading.Barrier = barrier, ev_bus: InMemoryEventBus = bus) -> None:
            b.wait()
            for j in range(10, 40):
                ev_bus.publish(
                    organization_id="org-1", event_type="ticket.updated", payload={"i": j}
                )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_sub = pool.submit(subscriber)
            f_pub = pool.submit(publisher)
            f_pub.result()
            seqs = f_sub.result()

        # Must be strictly monotonically increasing with ZERO duplicates.
        assert seqs == sorted(set(seqs))
        # Replay events 1..10 must all appear in order before any live events.
        assert seqs[:10] == list(range(1, 11))
        assert bus.subscriber_count("org-1") == 0


@pytest.mark.unit
def test_sse_overflow_sets_resync_required_flag() -> None:
    bus = InMemoryEventBus(max_events_per_org=100)
    for i in range(10):
        bus.publish(organization_id="org-o", event_type="t", payload={"i": i})
    sub = bus.subscribe(organization_id="org-o", after_seq=0, max_queue_size=3)
    assert sub.resync_required is True
    assert sub.dropped_count == 7
    sub.close()


@pytest.mark.integration
def test_outbound_webhook_streams_and_rejects_oversized_responses(
    client: TestClient,
    db_session: Session,
) -> None:
    owner = register_and_login(client, email="p7-bounded@example.com")
    tok = str(owner["access_token"])
    org = create_org(client, token=tok, name="P7 Bounded Org", slug="p7-bounded-org")
    org_id = str(org["id"])
    max_b = get_settings().webhook_max_response_bytes

    res = client.post(
        f"/api/v1/organizations/{org_id}/integrations",
        headers=auth_headers(tok),
        json={
            "provider_type": "webhook",
            "name": "Bounded Hook",
            "endpoint_url": "https://93.184.216.34/hook",
            "signing_secret": generate_webhook_secret(),
            "subscribed_events": ["ticket.created"],
        },
    )
    assert res.status_code == 201
    wh_id = str(res.json()["id"])
    svc = IntegrationService()

    # 1. Small 200 OK succeeds
    small_stream = _ChunkedByteStream([b'{"ok":true}'])
    c_ok = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, stream=small_stream, headers={"Content-Length": "11"})
        )
    )
    d_ok = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"id": "ok-1"},
        idempotency_key="p7-ok-1",
        http_client=c_ok,
        resolve_dns=False,
    )
    assert d_ok.status == "delivered"
    assert small_stream.closed is True

    # 2. Large Content-Length rejected WITHOUT reading response body
    big_cl_stream = _ChunkedByteStream([b"SENSITIVE_SECRET_BODY" * 100])
    c_big_cl = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                stream=big_cl_stream,
                headers={"Content-Length": str(max_b + 1024)},
            )
        )
    )
    d_cl = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"id": "cl-1"},
        idempotency_key="p7-cl-1",
        http_client=c_big_cl,
        resolve_dns=False,
    )
    assert d_cl.status == "failed"
    assert "outbound_response_too_large" in (d_cl.last_error or "")
    assert "SENSITIVE_SECRET_BODY" not in (d_cl.last_error or "")
    assert big_cl_stream.chunks_yielded == 0
    assert big_cl_stream.closed is True

    # 3. Missing/misleading Content-Length caught mid-stream (stops early & closes connection)
    chunk_size = 32768
    chunked_stream = _ChunkedByteStream([b"X" * chunk_size for _ in range(20)])
    c_chunked = httpx.Client(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, stream=chunked_stream))
    )
    d_chunk = svc.dispatch_event(
        db_session,
        organization_id=org_id,
        integration_id=wh_id,
        event_type="ticket.created",
        payload={"id": "ch-1"},
        idempotency_key="p7-ch-1",
        http_client=c_chunked,
        resolve_dns=False,
    )
    assert d_chunk.status == "failed"
    assert "outbound_response_too_large" in (d_chunk.last_error or "")
    # Must stop right after exceeding max_b (64 KiB -> 3 chunks of 32 KiB, NOT all 20!)
    assert chunked_stream.chunks_yielded <= 4
    assert chunked_stream.closed is True


@pytest.mark.integration
def test_observability_metrics_readiness_and_security_headers(client: TestClient) -> None:
    r_ready = client.get("/api/v1/ready")
    assert r_ready.status_code == 200
    assert "event_bus" in r_ready.json()["dependencies"]
    assert r_ready.headers["X-Content-Type-Options"] == "nosniff"
    assert r_ready.headers["X-Frame-Options"] == "DENY"
    assert r_ready.headers["Referrer-Policy"] == "no-referrer"

    r_metrics = client.get("/api/v1/metrics")
    assert r_metrics.status_code == 200
    body = r_metrics.json()
    assert body["http_requests_total"] >= 1
    assert "sse_active_subscribers" in body
    assert "http_latency_avg_ms" in body
