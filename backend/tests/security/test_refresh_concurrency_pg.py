"""PostgreSQL concurrency tests for atomic single-use refresh-token rotation.

Runs against a live PostgreSQL instance (non-superuser ``app_runtime`` role in CI).
Explicitly skipped on SQLite because SQLite does not reproduce PostgreSQL READ COMMITTED
row-level lock contention across independent connections.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.errors import UnauthorizedError
from app.core.security import hash_token
from app.core.tenant import apply_db_tenant_context
from app.modules.audit.models import AuditEvent
from app.modules.auth.models import RefreshToken
from app.modules.auth.service import AuthService

_IS_POSTGRES = os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql")


@pytest.mark.security
@pytest.mark.skipif(
    not _IS_POSTGRES,
    reason="Requires live PostgreSQL for row-lock concurrency verification (runs in CI)",
)
def test_concurrent_refresh_allows_at_most_one_winner_and_revokes_family(
    client: TestClient,
) -> None:
    settings = client.app.state.settings  # type: ignore[attr-defined]
    session_factory = client.app.state.session_factory  # type: ignore[attr-defined]
    service = AuthService(settings=settings)

    with session_factory() as setup_db:
        user = service.register(
            setup_db,
            email="concurrent-refresh@example.com",
            password="StrongPassword123!",
            full_name="Concurrent User",
        )
        _, raw_initial, _, _ = service.login(
            setup_db,
            email="concurrent-refresh@example.com",
            password="StrongPassword123!",
        )
        user_id = user.id

    barrier = threading.Barrier(2)

    def worker() -> tuple[str, str]:
        with session_factory() as worker_db:
            barrier.wait(timeout=10)
            try:
                _, new_refresh, _, _ = service.refresh(worker_db, raw_refresh_token=raw_initial)
                return ("ok", new_refresh)
            except UnauthorizedError as exc:
                worker_db.rollback()
                return ("error", exc.code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        results = [f.result(timeout=20) for f in futures]

    successes = [payload for status, payload in results if status == "ok"]
    errors = [payload for status, payload in results if status == "error"]

    # Exactly one request may win the atomic UPDATE; the loser must detect replay.
    assert len(successes) == 1, f"Expected exactly 1 winner, got {results}"
    assert errors == ["refresh_token_reused"], f"Expected replay error, got {results}"

    winning_replacement = successes[0]

    # Verify final DB state: NO active tokens remain, NO branching (exactly 2 rows).
    with session_factory() as check_db:
        initial_row = check_db.execute(
            select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_initial))
        ).scalar_one()
        family_tokens = (
            check_db.execute(
                select(RefreshToken).where(RefreshToken.family_id == initial_row.family_id)
            )
            .scalars()
            .all()
        )
        assert len(family_tokens) == 2
        assert all(tok.revoked_at is not None for tok in family_tokens)

        # Audit trail must record both the winning rotation and the detected replay.
        apply_db_tenant_context(check_db, org_id=None, bypass_rls=True)
        actions = {
            e.action
            for e in check_db.execute(select(AuditEvent).where(AuditEvent.actor_user_id == user_id))
            .scalars()
            .all()
        }
        assert "auth.token_refreshed" in actions
        assert "auth.refresh_replay_detected" in actions

    # Winner's replacement token must also be unusable because replay revoked the family.
    with session_factory() as verify_db:
        with pytest.raises(UnauthorizedError) as exc_info:
            service.refresh(verify_db, raw_refresh_token=winning_replacement)
        assert exc_info.value.code == "refresh_token_reused"


@pytest.mark.security
@pytest.mark.skipif(
    not _IS_POSTGRES,
    reason="Requires live PostgreSQL for row-lock concurrency verification (runs in CI)",
)
def test_concurrent_refresh_and_logout_leave_no_active_tokens(client: TestClient) -> None:
    settings = client.app.state.settings  # type: ignore[attr-defined]
    session_factory = client.app.state.session_factory  # type: ignore[attr-defined]
    service = AuthService(settings=settings)

    with session_factory() as setup_db:
        service.register(
            setup_db,
            email="concurrent-logout@example.com",
            password="StrongPassword123!",
            full_name="Concurrent Logout",
        )
        _, raw_initial, _, _ = service.login(
            setup_db,
            email="concurrent-logout@example.com",
            password="StrongPassword123!",
        )

    barrier = threading.Barrier(2)

    def do_refresh() -> None:
        with session_factory() as db:
            barrier.wait(timeout=10)
            try:
                service.refresh(db, raw_refresh_token=raw_initial)
            except UnauthorizedError:
                db.rollback()

    def do_logout() -> None:
        with session_factory() as db:
            barrier.wait(timeout=10)
            service.logout(db, raw_refresh_token=raw_initial, actor_user=None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(do_refresh)
        f2 = pool.submit(do_logout)
        f1.result(timeout=20)
        f2.result(timeout=20)

    with session_factory() as check_db:
        initial_row = check_db.execute(
            select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_initial))
        ).scalar_one()
        family_tokens = (
            check_db.execute(
                select(RefreshToken).where(RefreshToken.family_id == initial_row.family_id)
            )
            .scalars()
            .all()
        )
        assert all(tok.revoked_at is not None for tok in family_tokens)
