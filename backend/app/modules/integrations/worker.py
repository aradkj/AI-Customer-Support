"""Durable database-backed webhook delivery & automated retry worker.

Security & least-privilege architecture (Phase 6.2.1):
- Runs with a dedicated PostgreSQL role: ``NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE``.
- Startup fails closed via ``verify_worker_db_role()`` if the connected role has
  ``rolsuper`` or ``rolbypassrls``.
- Multi-tenant discovery calls the minimal ``SECURITY DEFINER`` RPC
  ``public.webhook_worker_discover_due_orgs(p_now, p_limit)``, which returns **only**
  ``organization_id`` values — zero payloads, ticket data, or secrets.
- Every subsequent lease recovery, claim, read, delivery, and status update executes inside
  an explicit tenant-scoped transaction bound via ``apply_db_tenant_context()``.

Delivery semantics: **at-least-once**. Receivers MUST deduplicate using ``X-Idempotency-Key``.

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
from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.database import build_engine, build_session_factory
from app.core.tenant import apply_db_tenant_context
from app.modules.integrations.models import IntegrationInstance, WebhookDelivery
from app.modules.integrations.service import IntegrationService

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def verify_worker_db_role(session: Session) -> dict[str, object]:
    """Verify PostgreSQL worker role is strictly least-privilege (fail closed)."""
    if session.bind is None or session.bind.dialect.name != "postgresql":
        return {"role": "sqlite-local", "rolsuper": False, "rolbypassrls": False}
    row = session.execute(
        text(
            "SELECT current_user, r.rolsuper, r.rolbypassrls "
            "FROM pg_roles r WHERE r.rolname = current_user"
        )
    ).one()
    role_name, is_super, bypass_rls = str(row[0]), bool(row[1]), bool(row[2])
    if is_super or bypass_rls:
        raise RuntimeError(
            f"Worker database role '{role_name}' violates least-privilege policy "
            f"(rolsuper={is_super}, rolbypassrls={bypass_rls}). "
            "Configure WEBHOOK_WORKER_DATABASE_URL with a NOSUPERUSER NOBYPASSRLS role."
        )
    return {"role": role_name, "rolsuper": is_super, "rolbypassrls": bypass_rls}


@dataclass
class WorkerMetrics:
    """Bounded operational counters (no tenant IDs, customer data, or secrets)."""

    polls: int = 0
    orgs_discovered: int = 0
    tenant_errors: int = 0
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
                "orgs_discovered": self.orgs_discovered,
                "tenant_errors": self.tenant_errors,
                "claimed": self.claimed,
                "succeeded": self.succeeded,
                "failed": self.failed,
                "terminal_failures": self.terminal_failures,
                "skipped_disabled": self.skipped_disabled,
                "recovered_leases": self.recovered_leases,
                "last_poll_at": self.last_poll_at.isoformat() if self.last_poll_at else None,
            }


class WebhookDeliveryWorker:
    """Polls durable ``webhook_deliveries`` per tenant under strict FORCE RLS."""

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
            if settings.webhook_worker_database_url:
                worker_settings = settings.model_copy(
                    update={"database_url": settings.webhook_worker_database_url}
                )
            else:
                if settings.is_production:
                    raise RuntimeError(
                        "WEBHOOK_WORKER_DATABASE_URL must be configured in production."
                    )
                worker_settings = settings
            engine = build_engine(worker_settings)
            session_factory = build_session_factory(engine)
        self._session_factory = session_factory
        self._service = service or IntegrationService()
        self.worker_id = worker_id or f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        self._lease_seconds = lease_seconds or settings.webhook_lease_seconds
        self._batch_size = batch_size or settings.webhook_worker_batch_size
        self._http_client = http_client
        self._resolve_dns = resolve_dns
        self.metrics = WorkerMetrics()

    def _discover_due_orgs(self, session: Session, *, now: datetime, limit: int = 100) -> list[str]:
        """Discover organization IDs fairly via durable round-robin cursor with wraparound."""
        clamped_limit = max(1, min(int(limit), 500))
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            rows = session.execute(
                text(
                    "SELECT organization_id "
                    "FROM public.webhook_worker_discover_due_orgs(:p_now, :p_limit)"
                ),
                {"p_now": now, "p_limit": clamped_limit},
            ).all()
            return [str(r[0]) for r in rows]

        # SQLite dev/test round-robin cursor fallback backed by webhook_scheduler_state.
        # Atomic idempotent singleton initialization prevents UNIQUE constraint races
        # when multiple workers start against an empty table.
        # NOTE: SQLite does not support ``SELECT ... FOR UPDATE``; strict multi-replica
        # cursor serialization is guaranteed on PostgreSQL via the discovery RPC.
        session.execute(
            text(
                "INSERT INTO webhook_scheduler_state (id, last_org_id, updated_at) "
                "VALUES ('default', NULL, :u) "
                "ON CONFLICT(id) DO NOTHING"
            ),
            {"u": now},
        )
        cursor_row = session.execute(
            text("SELECT last_org_id FROM webhook_scheduler_state WHERE id = 'default'")
        ).first()
        cursor: str | None = str(cursor_row[0]) if cursor_row and cursor_row[0] else None

        due_filter = or_(
            and_(
                WebhookDelivery.status.in_(("pending", "failed")),
                WebhookDelivery.terminal_failure.is_(False),
                WebhookDelivery.attempts < WebhookDelivery.max_attempts,
                or_(
                    WebhookDelivery.next_retry_at.is_(None),
                    WebhookDelivery.next_retry_at <= now,
                ),
            ),
            and_(
                WebhookDelivery.status == "processing",
                WebhookDelivery.lease_expires_at.is_not(None),
                WebhookDelivery.lease_expires_at < now,
            ),
        )
        first_filter = (
            and_(due_filter, WebhookDelivery.organization_id > cursor)
            if cursor is not None
            else due_filter
        )
        results = [
            str(x)
            for x in session.execute(
                select(WebhookDelivery.organization_id)
                .where(first_filter)
                .distinct()
                .order_by(WebhookDelivery.organization_id.asc())
                .limit(clamped_limit)
            )
            .scalars()
            .all()
        ]
        if len(results) < clamped_limit and cursor is not None:
            wrap = [
                str(x)
                for x in session.execute(
                    select(WebhookDelivery.organization_id)
                    .where(and_(due_filter, WebhookDelivery.organization_id <= cursor))
                    .distinct()
                    .order_by(WebhookDelivery.organization_id.asc())
                    .limit(clamped_limit - len(results))
                )
                .scalars()
                .all()
            ]
            results.extend(wrap)

        new_cursor = results[-1] if results else None
        session.execute(
            text(
                "UPDATE webhook_scheduler_state SET last_org_id = :c, updated_at = :u "
                "WHERE id = 'default'"
            ),
            {"c": new_cursor, "u": now},
        )
        return results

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
        self, session: Session, *, now: datetime, organization_id: str
    ) -> list[tuple[str, str]]:
        """Atomically claim due deliveries strictly within one tenant context."""
        lease_until = now + timedelta(seconds=self._lease_seconds)
        due_filter = and_(
            WebhookDelivery.organization_id == organization_id,
            WebhookDelivery.terminal_failure.is_(False),
            WebhookDelivery.attempts < WebhookDelivery.max_attempts,
            WebhookDelivery.status.in_(("pending", "failed")),
            or_(
                WebhookDelivery.next_retry_at.is_(None),
                WebhookDelivery.next_retry_at <= now,
            ),
        )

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
                    WebhookDelivery.organization_id == org_id,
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

    def _process_org(self, *, organization_id: str, now: datetime) -> int:
        with self._session_factory() as session:
            apply_db_tenant_context(session, org_id=organization_id, bypass_rls=False)
            recovered = self._recover_expired_leases(session, now=now)
            if recovered:
                with self.metrics._lock:
                    self.metrics.recovered_leases += recovered
            claimed = self._claim_due_deliveries(session, now=now, organization_id=organization_id)
            session.commit()

        if not claimed:
            return 0

        with self.metrics._lock:
            self.metrics.claimed += len(claimed)

        for delivery_id, org_id in claimed:
            self._deliver_claimed(delivery_id=delivery_id, organization_id=org_id)
        return len(claimed)

    def run_once(
        self,
        *,
        organization_id: str | None = None,
        now: datetime | None = None,
        enforce_role: bool = False,
    ) -> int:
        """Execute a single multi-tenant poll/recover/claim/deliver cycle under FORCE RLS."""
        ts = now or _utc_now()
        with self.metrics._lock:
            self.metrics.polls += 1
            self.metrics.last_poll_at = ts

        if enforce_role:
            with self._session_factory() as session:
                verify_worker_db_role(session)

        if organization_id is not None:
            return self._process_org(organization_id=organization_id, now=ts)

        with self._session_factory() as session:
            org_ids = self._discover_due_orgs(session, now=ts)
            session.commit()

        if org_ids:
            with self.metrics._lock:
                self.metrics.orgs_discovered += len(org_ids)

        total_processed = 0
        for oid in org_ids:
            try:
                total_processed += self._process_org(organization_id=oid, now=ts)
            except Exception as exc:
                # Isolate tenant errors so one org never blocks delivery for other orgs.
                with self.metrics._lock:
                    self.metrics.tenant_errors += 1
                logger.exception(
                    "WebhookDeliveryWorker failed processing tenant (error=%s)",
                    type(exc).__name__,
                )
        return total_processed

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
        settings = get_settings()
        settings.validate_production_safety()
        with self._session_factory() as session:
            role_info = verify_worker_db_role(session)
        logger.info(
            "WebhookDeliveryWorker started (worker_id=%s, role=%s, poll=%.2fs)",
            self.worker_id,
            role_info["role"],
            settings.webhook_worker_poll_seconds,
        )
        ev = stop_event or threading.Event()
        while not ev.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("WebhookDeliveryWorker poll cycle failed")
            ev.wait(settings.webhook_worker_poll_seconds)
        logger.info("WebhookDeliveryWorker stopped (worker_id=%s)", self.worker_id)


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    get_settings().validate_production_safety()
    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: object) -> None:
        logger.info("Received signal %s; shutting down WebhookDeliveryWorker", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    WebhookDeliveryWorker().run_forever(stop_event=stop_event)


if __name__ == "__main__":
    main()
