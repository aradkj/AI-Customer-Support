# Phase 5 Milestone Report — Production-Grade Ticketing & Human Handoff System

## Metadata

- **Milestone:** Phase 5 — Ticketing & Human Handoff
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `1e5eaa6f8fda898191c7ad6bcbcf1ca709431506`
- **Implementation SHA:** `3a8ff69b52f16a4eef31cfff71d10d24a47fb99a`
- **CI Run (implementation):** [`52308445743`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52308445743) — **success (4/4 jobs passed)**
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow
- **ADR:** [ADR-0012](file:///c:/AI/AI-Customer-Support/docs/DECISIONS/ADR-0012-ticketing-and-idempotent-ai-handoff.md)

## Summary of Implementation

### 1. Database Models & Migration (`0006_phase5_ticketing_handoff`)
Created 4 tenant-isolated tables with foreign keys, check constraints, indexes, and PostgreSQL `FORCE ROW LEVEL SECURITY`:
- `tickets`: UUID, org-scoped `ticket_number` (`SUP-000001`), `customer_user_id`, `conversation_id`, `active_conversation_lock`, `agent_execution_id`, `subject`, `description`, `status`, `priority`, `category`, `source`, `handoff_reason`, `handoff_summary`, `evidence_refs_json`, `assigned_to_user_id`, `version`, `reopen_count`, lifecycle timestamps (`first_assigned_at`, `resolved_at`, `closed_at`, `reopened_at`, `created_at`, `updated_at`).
- `ticket_messages`: separates `customer_reply`, `operator_reply`, `internal_note`, and `system_event` with DB constraint `message_type != 'internal_note' OR is_internal = TRUE`.
- `ticket_assignment_history`: immutable assignment/reassignment/unassignment history.
- `ticket_escalations`: immutable escalation history with optional `(organization_id, ticket_id, idempotency_key)` uniqueness.

### 2. Ticket Lifecycle Transition Matrix
- `open` -> `assigned`, `in_progress`, `waiting_for_customer`, `waiting_for_internal_review`, `resolved`, `closed`
- `assigned` -> `open`, `in_progress`, `waiting_for_customer`, `waiting_for_internal_review`, `resolved`, `closed`
- `in_progress` -> `assigned`, `waiting_for_customer`, `waiting_for_internal_review`, `resolved`, `closed`
- `waiting_for_customer` -> `in_progress`, `waiting_for_internal_review`, `resolved`, `closed`
- `waiting_for_internal_review` -> `assigned`, `in_progress`, `waiting_for_customer`, `resolved`, `closed`
- `resolved` -> `open`, `in_progress`, `closed`
- `closed` -> `open` (explicit authorized reopen only; normal mutations return HTTP `409 ticket_closed`)

### 3. RBAC Permission Matrix
| Permission | VIEWER | SUPPORT_AGENT | SUPERVISOR | ORG_ADMIN | OWNER |
| --- | :---: | :---: | :---: | :---: | :---: |
| `ticket:customer_read` / `customer_write` (own) | Yes | Yes | Yes | Yes | Yes |
| `ticket:read` / `ticket:manage` (org) | No | Yes | Yes | Yes | Yes |
| `ticket:escalate` | No | Yes | Yes | Yes | Yes |
| `ticket:assign` | No | No | Yes | Yes | Yes |

### 4. Phase 4 AI-to-Human Handoff Integration
- Integrated `TicketService.create_or_get_handoff_ticket()` into `SupportAgentService.handle_customer_message_with_handoff()`.
- Automatically creates/reuses tickets on `handoff_recommended` and `abstained` outcomes; does **not** create tickets on normal `answered` resolutions.
- Maps outcomes to typed `HandoffReason` values (`customer_requested_human`, `insufficient_evidence`, `contradictory_evidence`, `outdated_evidence`, `prompt_injection_concern`, `high_risk_request`, `response_verification_failure`, `provider_failure`, `unsafe_request`, `other`).
- Idempotent via `UNIQUE (organization_id, agent_execution_id)` and `UNIQUE (organization_id, active_conversation_lock)`.
- Honest failure handling: if ticket creation fails, returns `ticket_creation_status="failed"` without losing the customer message or claiming an operator was notified.

### 5. REST APIs (`/api/v1/organizations/{org_id}/tickets`)
- **Customer:** `GET /my`, `POST ""`, `GET /{id}`, `GET /{id}/messages` (`is_internal=False`), `POST /{id}/messages`, `POST /{id}/reopen`
- **Operator:** `GET ""` (filtered/paginated/searchable), `GET /{id}/history` (includes private notes, assignments, escalations), `POST /{id}/assign`, `POST /{id}/unassign`, `POST /{id}/status`, `PATCH /{id}/priority`, `PATCH /{id}/category`, `POST /{id}/escalate`, `POST /{id}/internal-notes`, `POST /{id}/reply`, `POST /{id}/resolve`, `POST /{id}/close`

### 6. Audit Events
Emits transactional audit events for `ticket.created`, `ticket.handoff_created`, `ticket.handoff_deduplicated`, `ticket.assigned`, `ticket.reassigned`, `ticket.unassigned`, `ticket.status_changed`, `ticket.priority_changed`, `ticket.category_changed`, `ticket.escalated`, `ticket.internal_note_added`, `ticket.operator_reply_added`, `ticket.customer_reply_added`, `ticket.resolved`, `ticket.closed`, and `ticket.reopened`.

## Verification Results

### Local Verification
- **Ruff format & lint:** `132 files already formatted`, `All checks passed!`
- **SQLite Alembic round-trip (`0001`–`0006`):** passed
- **Full SQLite Pytest suite:** `114 passed, 7 skipped (PG-only), 0 failed` in `42.23s` (**88% total coverage**)

### GitHub Actions CI (`3a8ff69b52f16a4eef31cfff71d10d24a47fb99a`)
Run: [`52308445743`](https://github.com/aradkj/AI-Customer-Support/actions/runs/52308445743) — **completed / success** (full PostgreSQL suite including 4 new ticketing `FORCE RLS` tables passed under `app_runtime` `NOSUPERUSER NOBYPASSRLS`)

| Job | Job ID | Status | Conclusion |
| --- | --- | --- | --- |
| Backend (Lint, Migrations, Tests) | `161772648931` | completed | success |
| PostgreSQL Migrations & RLS Integration Tests | `161772648430` | completed | success |
| Frontend (Typecheck & Build) | `161772649035` | completed | success |
| Validate Docker Compose | `161772649017` | completed | success |

## Known Limitations & Deferred Phase 6 Work
- Full operator/admin dashboard UI, customer chat widget, real-time push notifications, email/webhook integrations, and SLA reporting belong to Phase 6/7.
- Ticket creation does not claim an operator has been notified or has read the ticket.
