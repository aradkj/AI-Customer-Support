"""Durable database-backed webhook delivery & automated retry worker.

Delivery semantics: **at-least-once**. Exactly-once HTTP delivery cannot be guaranteed across
a process crash between receiving a remote 2xx response and committing the local database
update. Receivers MUST deduplicate using ``X-Idempotency-Key``.

Run standalone in production:
    python -m app.modules.integrations.worker
"""

import logging
import signal
import socket
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.database import build_engine, build_session_factory
from app.core.tenant import apply_db_tenant_context
from app.modules.integrations.models import IntegrationInstance, WebhookDelivery
from app.modules.integrations.service import IntegrationService

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class WorkerMetrics:
    """Bounded operational counters (no tenant IDs, customer data, or secrets)."""

    polls: int = 0
    claimed: int = 0
    succeeded: int = 0
    failed: int = 0
    terminal_failures: int = 0
    skipped_disabled: int = 0
    recovered_leases: int = 0
    last_poll_at: datetime | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "polls": self.polls,
                "claimed": self.claimed,
                "succeeded": self.succeeded,
                "failed": self.failed,
                "terminal_failures": self.terminal_failures,
                "skipped_disabled": self.skipped_disabled,
                "recovered_leases": self.recovered_leases,
                "last_poll_at": self.last_poll_at.isoformat() if self.last_poll_at else None,
            }


class WebhookDeliveryWorker:
    """Polls durable ``webhook_deliveries`` records, claims with leases, and delivers them."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session] | None = None,
        service: IntegrationService | None = None,
        worker_id: str | None = None,
        lease_seconds: int | None = None,
        batch_size: int | None = None,
        http_client: httpx.Client | None = None,
        resolve_dns: bool = True,
    ) -> None:
        settings = get_settings()
        if session_factory is None:
            engine = build_engine(settings)
            session_factory = build_session_factory(engine)
        self._session_factory = session_factory
        self._service = service or IntegrationService()
        self.worker_id = worker_id or f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        self._lease_seconds = lease_seconds or settings.webhook_lease_seconds
        self._batch_size = batch_size or settings.webhook_worker_batch_size
        self._http_client = http_client
        self._resolve_dns = resolve_dns
        self.metrics = WorkerMetrics()

    def _recover_expired_leases(self, session: Session, *, now: datetime) -> int:
        res = session.execute(
            update(WebhookDelivery)
            .where(
                WebhookDelivery.status == "processing",
                WebhookDelivery.lease_expires_at.is_not(None),
                WebhookDelivery.lease_expires_at < now,
            )
            .values(
                status="failed",
                lease_owner=None,
                lease_expires_at=None,
                last_error="worker_lease_expired",
                next_retry_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        count = int(res.rowcount or 0)  # type: ignore[attr-defined]
        if count > 0:
            logger.warning("Recovered %d expired webhook delivery leases", count)
        return count

    def _claim_due_deliveries(
        self, session: Session, *, now: datetime, organization_id: str | None = None
    ) -> list[tuple[str, str]]:
        """Atomically claim due deliveries. Uses SKIP LOCKED on PostgreSQL."""
        lease_until = now + timedelta(seconds=self._lease_seconds)
        due_filter = and_(
            WebhookDelivery.terminal_failure.is_(False),
            WebhookDelivery.attempts < WebhookDelivery.max_attempts,
            or_(
                and_(
                    WebhookDelivery.status == "pending",
                    or_(
                        WebhookDelivery.next_retry_at.is_(None),
                        WebhookDelivery.next_retry_at <= now,
                    ),
                ),
                and_(
                    WebhookDelivery.status == "failed",
                    or_(
                        WebhookDelivery.next_retry_at.is_(None),
                        WebhookDelivery.next_retry_at <= now,
                    ),
                ),
            ),
        )
        if organization_id is not None:
            due_filter = and_(due_filter, WebhookDelivery.organization_id == organization_id)

        stmt = (
            select(WebhookDelivery.id, WebhookDelivery.organization_id)
            .where(due_filter)
            .order_by(WebhookDelivery.created_at.asc())
            .limit(self._batch_size)
        )
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)

        candidates = session.execute(stmt).all()
        claimed: list[tuple[str, str]] = []
        for delivery_id, org_id in candidates:
            upd = session.execute(
                update(WebhookDelivery)
                .where(
                    WebhookDelivery.id == delivery_id,
                    WebhookDelivery.status.in_(("pending", "failed")),
                    WebhookDelivery.terminal_failure.is_(False),
                    WebhookDelivery.attempts < WebhookDelivery.max_attempts,
                )
                .values(
                    status="processing",
                    attempts=WebhookDelivery.attempts + 1,
                    lease_owner=self.worker_id,
                    lease_expires_at=lease_until,
                    last_attempt_at=now,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            )
            if upd.rowcount == 1:  # type: ignore[attr-defined]
                claimed.append((str(delivery_id), str(org_id)))
        return claimed

    def run_once(
        self,
        *,
        organization_id: str | None = None,
        now: datetime | None = None,
    ) -> int:
        """Execute a single poll/recover/claim/deliver cycle. Returns count processed."""
        ts = now or _utc_now()
        with self.metrics._lock:
            self.metrics.polls += 1
            self.metrics.last_poll_at = ts

        claimed: list[tuple[str, str]] = []
        with self._session_factory() as session:
            # If scoped to an org (e.g. non-superuser app_runtime worker test), bind RLS context.
            if organization_id is not None:
                apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
            recovered = self._recover_expired_leases(session, now=ts)
            if recovered:
                with self.metrics._lock:
                    self.metrics.recovered_leases += recovered
            claimed = self._claim_due_deliveries(session, now=ts, organization_id=organization_id)
            session.commit()

        if not claimed:
            return 0

        with self.metrics._lock:
            self.metrics.claimed += len(claimed)

        for delivery_id, org_id in claimed:
            self._deliver_claimed(delivery_id=delivery_id, organization_id=org_id)
        return len(claimed)

    def _deliver_claimed(self, *, delivery_id: str, organization_id: str) -> None:
        with self._session_factory() as session:
            apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
            delivery = session.execute(
                select(WebhookDelivery).where(
                    WebhookDelivery.id == delivery_id,
                    WebhookDelivery.organization_id == organization_id,
                )
            ).scalar_one_or_none()
            if delivery is None:
                return
            inst = session.execute(
                select(IntegrationInstance).where(
                    IntegrationInstance.id == delivery.integration_id,
                    IntegrationInstance.organization_id == organization_id,
                )
            ).scalar_one_or_none()
            if inst is None or inst.status != "active":
                delivery.status = "skipped"
                delivery.terminal_failure = True
                delivery.lease_owner = None
                delivery.lease_expires_at = None
                delivery.next_retry_at = None
                delivery.last_error = "Integration is disabled or deleted."
                delivery.updated_at = _utc_now()
                session.commit()
                with self.metrics._lock:
                    self.metrics.skipped_disabled += 1
                return

            self._service.execute_claimed_delivery(
                session,
                inst=inst,
                delivery=delivery,
                organization_id=organization_id,
                http_client=self._http_client,
                resolve_dns=self._resolve_dns,
            )
            session.commit()
            with self.metrics._lock:
                if delivery.status == "delivered":
                    self.metrics.succeeded += 1
                elif delivery.terminal_failure:
                    self.metrics.terminal_failures += 1
                    self.metrics.failed += 1
                else:
                    self.metrics.failed += 1

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        interval = get_settings().webhook_worker_poll_seconds
        ev = stop_event or threading.Event()
        logger.info(
            "WebhookDeliveryWorker started (worker_id=%s, poll=%.2fs)", self.worker_id, interval
        )
        while not ev.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("WebhookDeliveryWorker poll cycle failed")
            ev.wait(interval)
        logger.info("WebhookDeliveryWorker stopped (worker_id=%s)", self.worker_id)


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: object) -> None:
        logger.info("Received signal %s; shutting down WebhookDeliveryWorker", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    WebhookDeliveryWorker().run_forever(stop_event=stop_event)


if __name__ == "__main__":
    main()
