"""Real PostgreSQL concurrency & FORCE RLS tests for ticket_counters (non-superuser role)."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.auth.models import User
from app.modules.tickets.models import TicketCounter
from app.modules.tickets.service import TicketService
from tests.conftest import create_org, register_and_login


@pytest.mark.security
def test_postgres_concurrent_ticket_numbers_and_counter_rls(
    client: TestClient,
    db_session: Session,
) -> None:
    if db_session.bind is None or db_session.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL concurrency & FORCE RLS test requires live PostgreSQL")

    oa = register_and_login(client, email="pgconc-a@example.com")
    tok_a = str(oa["access_token"])
    uid_a = str(oa["user"]["id"])
    org_a = create_org(client, token=tok_a, name="PG Conc A", slug="pg-conc-a")
    org_a_id = str(org_a["id"])

    ob = register_and_login(client, email="pgconc-b@example.com")
    tok_b = str(ob["access_token"])
    org_b = create_org(client, token=tok_b, name="PG Conc B", slug="pg-conc-b")
    org_b_id = str(org_b["id"])

    session_factory = client.app.state.session_factory  # type: ignore[attr-defined]
    workers = 6
    barrier = Barrier(workers)

    def _create_one(idx: int) -> str:
        s = session_factory()
        try:
            apply_db_tenant_context(s, org_id=org_a_id, bypass_rls=False)
            actor = s.get(User, uid_a)
            assert actor is not None
            barrier.wait(timeout=10)
            ticket = TicketService().create_ticket(
                s,
                organization_id=org_a_id,
                actor=actor,
                subject=f"Concurrent {idx}",
                description="Real PG concurrency test",
            )
            return ticket.ticket_number
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        numbers = list(pool.map(_create_one, range(workers)))

    assert len(set(numbers)) == workers
    assert sorted(numbers) == [f"SUP-{i:06d}" for i in range(1, workers + 1)]

    # Verify FORCE RLS on ticket_counters: Org B cannot read or spoof Org A's counter
    apply_db_tenant_context(db_session, org_id=org_b_id, bypass_rls=False)
    rows = db_session.execute(select(TicketCounter)).scalars().all()
    assert all(r.organization_id == org_b_id for r in rows)

    db_session.add(TicketCounter(organization_id=org_a_id, next_number=999))
    with pytest.raises(ProgrammingError):
        db_session.flush()
    db_session.rollback()
