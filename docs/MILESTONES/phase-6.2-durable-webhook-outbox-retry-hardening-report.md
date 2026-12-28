# Phase 6.2 Milestone Report — Durable Webhook Outbox, Automated Retry & Final Integration Security Hardening

## Metadata

- **Milestone:** Phase 6.2 — Durable Webhook Outbox, Automated Retry & Final Integration Security Hardening
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `47a1928082b4623422dc0f6a3f3f4b5c3470c38d`
- **Main Implementation Commit:** `f67bf351fe131e04db5c0ed06472ba8f29dafac3`
- **PG RLS Context Fix Commit:** `4b768ba559b5cbc77b790a71af52e299f3a4b48d`
- **PG RLS Test Setup Fix Commits:** `0d8d3bfc18bdb941d24e1712c7619a91253f479d`, `3e8835cf12f006f6ae57e94fa278de01a8feabc7`
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Changes

### 1. Durable Webhook Delivery Outbox (`0010_phase6_2_durable_outbox`)
- Extended `webhook_deliveries` with `payload_json`, `payload_version`, `terminal_failure`, `lease_owner`, `lease_expires_at`, `last_attempt_at`.
- Added `'processing'` to `ck_webhook_deliveries_status` (SQLite `batch_alter_table` + PostgreSQL constraint swap).
- Added due-delivery index `ix_webhook_deliveries_due` on `(status, next_retry_at, lease_expires_at)`.
- Preserved existing `ENABLE ROW LEVEL SECURITY` / `FORCE ROW LEVEL SECURITY` policy on `webhook_deliveries`.

### 2. Automated Durable Retry Worker (`integrations/worker.py`, `docker-compose.yml`)
- Implemented `WebhookDeliveryWorker` running directly against durable database state (`python -m app.modules.integrations.worker`).
- **Delivery semantics:** honest **at-least-once** with stable `X-Idempotency-Key` across attempts (exactly-once HTTP delivery cannot be guaranteed across a crash between remote 2xx and local DB commit).
- Uses `SELECT ... FOR UPDATE SKIP LOCKED` on PostgreSQL and atomic conditional `UPDATE` on SQLite.
- Recovers expired `processing` leases (`lease_expires_at < now`).
- Skips disabled integrations, marks permanent SSRF/config/4xx errors as `terminal_failure=True` immediately (never retried indefinitely), and applies exponential backoff with bounded jitter.
- Exposes bounded, tenant-safe operational metrics (`GET /api/v1/organizations/{org_id}/integrations/deliveries/metrics`).
- Added standalone `worker` service to `docker-compose.yml` sharing DB/config/env with `backend`.

### 3. Corrected Manual Retry & Force-Retry Semantics (`integrations/service.py`, `router.py`)
- `retry_delivery()` now persists and transmits the **exact original `payload_json`**, `event_type`, and `idempotency_key` (removed the synthetic `{"retry": true}` bug).
- Enforces `next_retry_at <= now`, `max_attempts`, `terminal_failure`, and active integration status.
- Added dedicated permission-controlled `POST /{integration_id}/deliveries/{delivery_id}/force-retry` that overrides `next_retry_at` and records an explicit `integration.delivery_force_retried` audit event.
- Re-applied transaction-local `apply_db_tenant_context()` inside `execute_claimed_delivery()` so PostgreSQL `FORCE RLS` stays bound after the preceding claim commit.

### 4. Transactional Business Event Dispatch (`integrations/outbox.py`, `tickets/service.py`)
- Added `enqueue_org_event()` persisting outbox rows in the **same DB transaction** as ticket mutations (no network I/O inside `TicketService` transactions).
- Wired all 9 ticket lifecycle events: `ticket.created`, `ticket.assigned`, `ticket.status_changed`, `ticket.priority_changed`, `ticket.operator_reply_added`, `ticket.customer_reply_added`, `ticket.resolved`, `ticket.closed`, `ticket.reopened`.
- Explicitly excludes `ticket.internal_note_added` and rejects secret/internal-note keys and oversized payloads (`> 128 KiB`).

### 5. SSRF Final Hardening (`integrations/security.py`)
- `_is_prohibited_ip()` now fails closed on `not ip.is_global` and explicitly rejects RFC 6598 CGNAT `100.64.0.0/10`, loopback, private, link-local, multicast, reserved, unspecified, and IPv4-mapped IPv6 addresses.
- `PinnedIPNetworkBackend.connect_tcp()` validates that requested `host` and `port` strictly match `ResolvedWebhookTarget` (`ssrf_target_mismatch` otherwise), preventing reuse of a pinned client for unrelated targets.

### 6. Maintained AES-256-GCM Secret Encryption (`integrations/security.py`, `core/config.py`)
- Replaced custom HMAC-CTR Encrypt-then-MAC with `cryptography` **AES-256-GCM** (`v2:<key_id>:<nonce_12B>:<ct_and_tag>`), 96-bit CSPRNG nonce, and AAD binding `v2:<key_id>:<organization_id>`.
- Added multi-key rotation ring via `WEBHOOK_ENCRYPTION_KEY_ID` and `WEBHOOK_ENCRYPTION_PREVIOUS_KEYS`.
- `Settings.validate_production_safety()` now fails startup in production if dedicated `WEBHOOK_ENCRYPTION_KEY` (< 32 chars) is missing.

### 7. SSE Dependency Boundary & Integrations UI
- `events/router.py` now resolves `EventBus` via FastAPI dependency `get_event_bus()`.
- Updated `IntegrationsPage.tsx` with Durable Outbox Summary metrics, `payload_version`, `terminal` failure badge, lease/next-retry/delivered timestamps, retry eligibility gating, audited `Force Retry`, and honest at-least-once / worker-process wording.

## Verification Results

### Local Verification
- **Backend Ruff check & format:** `All checks passed!`
- **SQLite Alembic round-trip (`0001`–`0010`):** passed (`upgrade head` → `downgrade base` → `upgrade head`).
- **Full SQLite Pytest suite:** `147 passed, 9 skipped (PG-only), 0 failed` (**87% total coverage**).
- **Frontend strict TypeScript & Vite build:** passed (`191.22 kB`, `374ms`).

### GitHub Actions CI
- **Run `52326163272` (`f67bf35`):** 4/5 passed (Backend, Frontend, Docker Compose incl. `worker`, Playwright E2E); PG RLS caught missing `apply_db_tenant_context()` after claim commit (`StaleDataError` — fixed in `4b768ba`).
- **Run `52326630956` (`4b768ba`):** 4/5 passed; PG RLS verified fix and caught unscoped test-setup `INSERT` (fixed in `0d8d3bf`).
- **Run `52327119747` (`0d8d3bf`):** 4/5 passed; PG RLS hit **155/156 passed** (single unscoped test read of `AuditEvent`, fixed in `3e8835c`).
- **Commit `3e8835cf12f006f6ae57e94fa278de01a8feabc7`:** GitHub REST API returned HTTP 403 unauthenticated rate-limit when polling from this workstation; check https://github.com/aradkj/AI-Customer-Support/actions directly for the final 5/5 green run status.

## Known Limitations & Deployment Requirements
- `InMemoryEventBus` remains single-worker/process-local; multi-replica deployments should inject a shared `EventBus` implementation (e.g., Redis Pub/Sub or Streams) via `get_event_bus`.
- Outbound webhook delivery provides **at-least-once** semantics; receivers must deduplicate via `X-Idempotency-Key`.
- Production deployments must set a dedicated `WEBHOOK_ENCRYPTION_KEY` (>= 32 chars) via KMS/secrets manager and run the standalone `worker` service (`python -m app.modules.integrations.worker`).
- Live external third-party webhook credentials are not configured in CI; outbound delivery, retry, and lease recovery are verified deterministically.
