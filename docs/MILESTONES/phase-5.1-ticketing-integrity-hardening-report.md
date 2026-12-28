# Phase 5.1 Milestone Report — Ticketing Authorization, Lifecycle Integrity & Concurrency Hardening

## Metadata

- **Milestone:** Phase 5.1 — Ticketing Authorization, Lifecycle Integrity & Concurrency Hardening
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `4e2966b61775c33da865c5aa57b399ab1ea76b6d`
- **Implementation SHA:** `88c64c391873f5fcb689769422c2d2e11641c57a`
- **CI Run (implementation):** [`52310645864`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52310645864) — **success (4/4 jobs passed)**
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow
- **ADR:** [ADR-0012](file:///c:/AI/AI-Customer-Support/docs/DECISIONS/ADR-0012-ticketing-and-idempotent-ai-handoff.md)

## Reproduced Defects & Root Causes

1. **RBAC bypass in escalation:** `escalate_ticket()` required only `Permission.TICKET_ESCALATE` and accepted `new_assignee_id` without checking `Permission.TICKET_ASSIGN` at either the API or service boundary, letting `SUPPORT_AGENT` assign tickets through escalation.
2. **Lifecycle violation in escalation:** `ALLOWED_TICKET_TRANSITIONS` forbids `resolved -> waiting_for_internal_review`, `closed -> waiting_for_internal_review`, and `waiting_for_internal_review -> waiting_for_internal_review`, yet `escalate_ticket()` hardcoded `status = 'waiting_for_internal_review'` directly without consulting `is_valid_transition()`, risking silently reactivating a `resolved` ticket with `active_conversation_lock = NULL`.
3. **Ticket-number concurrency race:** `_next_ticket_number()` computed `COUNT(*) + 1`, allowing concurrent transactions in the same organization to allocate colliding ticket numbers.
4. **Adjacent lock/idempotency edge cases:** Customer ticket creation and reopening could trigger unhandled `IntegrityError` on `active_conversation_lock`, and concurrent escalations with the same `idempotency_key` needed `IntegrityError` recovery.

## Implemented Hardening

### 1. RBAC Enforcement (API + Service Boundary)
- Added `TicketService._require_actor_permission()` resolving the actor's active `OrganizationMembership` and failing closed with `ForbiddenError` (`permission_denied`).
- Enforced `Permission.TICKET_ASSIGN` whenever `new_assignee_id is not None` in both `tickets/router.py` and `TicketService.escalate_ticket()` **before** any mutation, history record, or audit event.

### 2. Authoritative Lifecycle & Conversation-Lock Integrity
- `escalate_ticket()` now returns:
  - `409 ticket_closed` on `closed` tickets,
  - `409 ticket_resolved_requires_reopen` on `resolved` tickets (never silently reopens),
  - updates priority/escalation history cleanly when already `waiting_for_internal_review`,
  - validates `is_valid_transition(current, TicketStatus.WAITING_FOR_INTERNAL_REVIEW)` for all other states.
- `create_ticket()` and `transition_status()` (reopen) translate `active_conversation_lock` collisions to deterministic HTTP `409 active_conversation_ticket_conflict`.
- `escalate_ticket()` handles concurrent duplicate `idempotency_key` inserts via `IntegrityError` rollback and winner retrieval.

### 3. Atomic Per-Organization Ticket-Number Allocator (`0007_phase5_1_ticket_counters`)
- Added `TicketCounter` (`ticket_counters`) table with `CHECK (next_number >= 1)` and PostgreSQL `FORCE ROW LEVEL SECURITY`.
- Migration backfills counters for existing organizations from `tickets` so existing ticket numbers remain unchanged.
- Replaced `COUNT(*) + 1` with a single atomic `INSERT ... ON CONFLICT (organization_id) DO UPDATE SET next_number = ticket_counters.next_number + 1 RETURNING next_number - 1` statement (cross-dialect for PostgreSQL and SQLite 3.35+).
- Used by both customer ticket creation and AI handoff ticket creation; rolls back transactionally if ticket insertion fails.

## Verification Results

### Local Verification
- **Ruff format & lint:** `All checks passed!` (`136` files)
- **SQLite Alembic round-trip (`0001`–`0007`):** passed
- **Full SQLite Pytest suite:** `117 passed, 8 skipped (PG-only), 0 failed` in `46.41s` (**88% total coverage**)

### GitHub Actions CI (`88c64c391873f5fcb689769422c2d2e11641c57a`)
Run: [`52310645864`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52310645864) — **completed / success** (real 6-thread PG concurrency + `ticket_counters` `FORCE RLS` passed under `app_runtime` `NOSUPERUSER NOBYPASSRLS`)

| Job | Job ID | Status | Conclusion |
| --- | --- | --- | --- |
| Backend (Lint, Migrations, Tests) | `161780093189` | completed | success |
| PostgreSQL Migrations & RLS Integration Tests | `161780093493` | completed | success |
| Frontend (Typecheck & Build) | `161780093601` | completed | success |
| Validate Docker Compose | `161780093575` | completed | success |

### New Test Modules
- [test_tickets_escalation_authorization.py](file:///c:/AI/AI-Customer-Support/backend/tests/security/test_tickets_escalation_authorization.py)
- [test_tickets_lifecycle_integrity.py](file:///c:/AI/AI-Customer-Support/backend/tests/security/test_tickets_lifecycle_integrity.py)
- [test_ticket_number_concurrency.py](file:///c:/AI/AI-Customer-Support/backend/tests/integration/test_ticket_number_concurrency.py)
- [test_postgres_ticket_concurrency.py](file:///c:/AI/AI-Customer-Support/backend/tests/security/test_postgres_ticket_concurrency.py) (real 6-thread synchronized PostgreSQL concurrency + `ticket_counters` `FORCE RLS` under `app_runtime`)

## Remaining Limitations & Residual Risks
- Local environment lacks Docker/PostgreSQL; live PostgreSQL concurrency and `FORCE RLS` execution run in GitHub Actions against `pgvector/pgvector:pg16` as non-superuser `app_runtime`.
- Full operator/admin dashboards, notifications, and SLA reporting remain deferred to Phase 6/7.
