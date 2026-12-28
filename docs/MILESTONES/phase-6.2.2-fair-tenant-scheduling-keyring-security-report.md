# Phase 6.2.2 Milestone Report — Fair Multi-Tenant Webhook Scheduling & Encryption Key-Ring Security

## Metadata

- **Milestone:** Phase 6.2.2 — Fair Multi-Tenant Webhook Scheduling & Encryption Key-Ring Security
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `eaa9158aff19bbb6a283779eb5f6a5204c312d9a`
- **Implementation Commit:** `e3562142d0271a1a90d14fc7d7fd507a16842d0e`
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Changes

### 1. Durable Fair Round-Robin Discovery (`0012_phase6_2_2_fair_scheduler`)
- Added singleton control-plane table `public.webhook_scheduler_state` (`id`, `last_org_id`, `updated_at`), locked down with `REVOKE ALL FROM PUBLIC` (revoked from both `app_runtime` and `webhook_worker`).
- Replaced first-page-only discovery RPC with a concurrency-safe **durable round-robin cursor with wraparound** using `SELECT ... FOR UPDATE` on `webhook_scheduler_state`.
- Strict NULL-safe limit clamping: `v_limit := LEAST(GREATEST(COALESCE(p_limit, 100), 1), 500)`.
- Added matching `WebhookSchedulerState` SQLAlchemy model and SQLite round-robin fallback in `worker.py`.

### 2. Dedicated Non-Login Discovery Function Owner (`docs/OPERATIONS/webhook-worker-roles.sql`)
- Provisioned dedicated `webhook_discovery_owner` role (`NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE`) with minimal column-level `SELECT` on `webhook_deliveries` and `SELECT, UPDATE` on `webhook_scheduler_state`.
- Transferred ownership of `public.webhook_worker_discover_due_orgs(timestamptz, integer)` to `webhook_discovery_owner`; revoked `EXECUTE` from `PUBLIC`; granted `EXECUTE` **only** to `webhook_worker`.
- `webhook_worker` stays `NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE` and cannot `SET ROLE webhook_discovery_owner` or read `webhook_scheduler_state` directly.

### 3. Complete Encryption Key-Ring Security Hardening (`core/config.py`)
- Extracted shared `_validate_production_key_material(key, label=...)` helper enforcing `>= 32` characters, `>= 8` distinct characters, and zero known development/placeholder markers (`dev-only-`, `change-me`, `placeholder`, `dev-only-webhook-encryption-key`) on **both** the active `WEBHOOK_ENCRYPTION_KEY` **and every** configured entry in `WEBHOOK_ENCRYPTION_PREVIOUS_KEYS`, without ever revealing key material in error messages or logs.

## Verification Results
- **Local:**
  - Ruff format & check: `All checks passed!`
  - SQLite Alembic round-trip (`0001`–`0012`): passed
  - Phase 6.2.2 fairness/concurrency/keyring suite: `3 passed in 9.30s` (incl. 115-org starvation test with restart and 2-worker concurrency test)
- **GitHub Actions CI:** Unauthenticated GitHub REST API returned HTTP 403 rate limit when polling `e3562142d0271a1a90d14fc7d7fd507a16842d0e`; verify directly at https://github.com/aradkj/AI-Customer-Support/actions.
