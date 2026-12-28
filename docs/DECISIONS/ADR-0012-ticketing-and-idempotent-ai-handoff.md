# ADR-0012: Ticketing Domain, Optimistic Concurrency & Idempotent AI Handoff

## Status
Accepted (Phase 5)

## Context
Phase 4 produces typed support-agent outcomes (`answered`, `clarification`, `abstained`, `handoff_recommended`, `refused`). Without a persistent ticketing subsystem, handoff recommendations could not be reliably triaged, assigned, escalated, or audited by human operators. Furthermore, repeated messages or concurrent retries must never produce duplicate active tickets, and internal operator notes must never leak into customer-facing APIs or AI conversation history.

## Decisions
1. **Cross-dialect idempotency lock (`active_conversation_lock`):** `tickets.active_conversation_lock` is populated with `conversation_id` while a ticket is active (`open`..`waiting_for_internal_review`) and cleared to `NULL` on `resolved`/`closed`. Combined with `UNIQUE (organization_id, active_conversation_lock)` and `UNIQUE (organization_id, agent_execution_id)`, both SQLite and PostgreSQL enforce at most one active handoff ticket per conversation without dialect-specific partial indexes.
2. **Optimistic concurrency (`version`):** Every mutable ticket operation performs a conditional `UPDATE ... WHERE version = :expected` incrementing `version`, returning HTTP `409 ticket_version_conflict` on concurrent modification.
3. **Database-enforced note privacy:** `ticket_messages` carries a `CHECK (message_type != 'internal_note' OR is_internal = TRUE)` constraint. Internal notes are never written to `conversation_messages` and are strictly filtered out of customer endpoints.
4. **Honest handoff semantics:** AI handoff creates a real ticket and records a `system_event` explicitly noting that no human operator has been notified yet. If ticket creation fails, the customer message and `AgentExecution` remain persisted and `ticket_creation_status="failed"` is returned honestly.
5. **Least-privilege RBAC & PostgreSQL `FORCE RLS`:** All 5 ticketing tables (`tickets`, `ticket_messages`, `ticket_assignment_history`, `ticket_escalations`, `ticket_counters`) enable `FORCE ROW LEVEL SECURITY` scoped by `app.current_org_id`. `VIEWER` has customer-own access only; `SUPPORT_AGENT` can manage/escalate priority without assigning; `SUPERVISOR+` can assign/reassign/unassign (including via escalation). Both API and service boundaries enforce `TICKET_ASSIGN`.
6. **Atomic per-organization ticket-number allocation (Phase 5.1):** Replaced `COUNT(*) + 1` with a dedicated `ticket_counters` table (`0007_phase5_1_ticket_counters`) using a single atomic `INSERT ... ON CONFLICT (organization_id) DO UPDATE SET next_number = ticket_counters.next_number + 1 RETURNING next_number - 1` statement compatible with both PostgreSQL (`READ COMMITTED` row locking) and SQLite 3.35+. Failed ticket creation rolls back the counter increment transactionally.
7. **Authoritative lifecycle enforcement on escalation (Phase 5.1):** Escalation never silently reopens `resolved` or `closed` tickets (returns `409 ticket_resolved_requires_reopen` / `409 ticket_closed`), validates `is_valid_transition()` for active states, and handles already-`waiting_for_internal_review` tickets cleanly without invalid self-transitions. Reopening and customer ticket creation translate `active_conversation_lock` conflicts to HTTP `409 active_conversation_ticket_conflict`.

## Consequences
- No external queue/broker dependency (Redis/Celery/Kafka) is required for Phase 5.
- Full operator dashboards, real-time notifications, and SLA reporting remain cleanly deferred to Phase 6/7.
