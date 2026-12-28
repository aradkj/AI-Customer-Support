# Phase 6.2.1 Milestone Report — Worker Least-Privilege Isolation, Legacy Secret Compatibility & Production Key Enforcement

## Metadata

- **Milestone:** Phase 6.2.1 — Worker Least-Privilege Isolation, Legacy Secret Compatibility & Production Key Enforcement
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `4e9bb971ad40009418416b51c6e2da06446bbb6c`
- **Implementation Commit:** `fba11daefbfd0f0b514f23f9bbc7d8d66c74fe86`
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Remediation

### 1. Least-Privilege Worker Discovery RPC (`0011_phase6_2_1_worker_discovery`)
- Created minimal PostgreSQL `SECURITY DEFINER` function `public.webhook_worker_discover_due_orgs(p_now timestamptz, p_limit integer)` with fixed `SET search_path = public, pg_temp`.
- Returns **only** `organization_id` values with due pending/failed deliveries or expired processing leases — zero payloads, ticket data, secrets, or integration configuration.
- `REVOKE ALL ... FROM PUBLIC;`, with `EXECUTE` granted only to the dedicated `webhook_worker` role (`NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`).

### 2. Multi-Tenant Unscoped Worker Polling & Runtime Role Check (`integrations/worker.py`)
- Added `verify_worker_db_role(session)` querying `pg_roles` for `current_user`; startup fails closed if `rolsuper` or `rolbypassrls` is `True`.
- Updated `WebhookDeliveryWorker.run_once()` (no `organization_id` argument) to discover eligible tenant IDs via `webhook_worker_discover_due_orgs()`, then recover expired leases, claim due deliveries (`FOR UPDATE SKIP LOCKED` on PostgreSQL, atomic conditional `UPDATE` on SQLite), and execute deliveries inside **separate per-tenant transactions** bound via `apply_db_tenant_context()`.
- Wrapped each tenant iteration in `try/except` so one tenant's recoverable error never blocks other organizations.

### 3. Legacy Phase 6.1 `v1` Secret Compatibility & Safe Lazy Migration (`integrations/security.py`, `service.py`)
- Recovered the exact historical Phase 6.1 HMAC-SHA256 CTR Encrypt-then-MAC algorithm (from commit `c87a70f`) as `decrypt_legacy_v1_secret()`.
- Added `decrypt_secret_with_legacy()` dual-read returning `(plaintext, is_legacy_v1)`. All new/rotated secrets continue to use **AES-256-GCM `v2`**.
- Implemented conditional compare-and-swap lazy migration (`WHERE signing_secret_encrypted = :old_env`) so concurrent secret rotation is never overwritten; preserves `signing_secret_digest` and `secret_hint`, and records redacted audit event `integration.secret_migrated_v1_to_v2` (no plaintext or ciphertext).

### 4. Production Encryption Key Fail-Closed Policy & Compose Hardening (`core/config.py`, `docker-compose.yml`, `.env.example`)
- Strengthened `Settings.validate_webhook_encryption_config()` to validate `WEBHOOK_ENCRYPTION_KEY_ID` format, `WEBHOOK_ENCRYPTION_PREVIOUS_KEYS` format and uniqueness, and in production reject missing keys, `< 32` chars, low entropy (`< 8` unique chars), and known development placeholders (`dev-only-`, `change-me`, `placeholder`, `dev-only-webhook-encryption-key`).
- Enforced validation in both API and worker startup.
- Removed hardcoded `dev-only-webhook-encryption-key-change-me` fallback and bootstrap `support` DB credentials from `docker-compose.yml` `worker` service; switched worker to `WEBHOOK_WORKER_DATABASE_URL`.
- Updated `.env.example` with empty production-secret placeholders.

### 5. CI Provisioning (`.github/workflows/ci.yml`)
- Provisioned dedicated `webhook_worker` role (`NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`) alongside `app_runtime`, granting table access strictly to `webhook_deliveries`, `integration_instances`, `audit_events` (INSERT), and `EXECUTE` on `webhook_worker_discover_due_orgs`.
- Added `test_unscoped_worker_run_once_discovers_and_delivers_multiple_tenants` verifying unscoped `worker.run_once(enforce_role=True)` across two orgs with real `webhook_worker` cross-tenant read denial.

## Verification Results
- **Local:**
  - Ruff check & format: `All checks passed!`
  - SQLite Alembic round-trip (`0001`–`0011`): passed
  - Targeted Phase 6.1 / 6.2 / 6.2.1 security suite: `31 passed in 7.04s`
- **GitHub Actions CI (`52329033160` on `fba11daefbfd0f0b514f23f9bbc7d8d66c74fe86`):** **5/5 passed**
  - https://github.com/aradkj/AI-Customer-Support/actions/runs/52329033160
  - `161843009788` | Backend (Lint, Migrations, Tests) | **success**
  - `161843009601` | PostgreSQL Migrations & RLS Integration Tests (dedicated `webhook_worker` `NOSUPERUSER NOBYPASSRLS` + unscoped `run_once()`) | **success**
  - `161843009140` | Validate Docker Compose | **success**
  - `161843009978` | Frontend (Typecheck & Build) | **success**
  - `161843009916` | Browser E2E (Playwright) | **success**

## Known Limitations & Deployment Steps
1. Provision `app_runtime` and `webhook_worker` roles with `NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`.
2. Run Alembic migrations (`0001`–`0011`) with a privileged deployment identity.
3. Grant `EXECUTE` on `public.webhook_worker_discover_due_orgs(timestamptz, integer)` to `webhook_worker`.
4. Configure dedicated `WEBHOOK_ENCRYPTION_KEY` (>= 32 chars, high entropy) via KMS/secrets manager and `WEBHOOK_WORKER_DATABASE_URL`.
5. `InMemoryEventBus` remains process-local; webhook delivery remains **at-least-once** (`X-Idempotency-Key` deduplication required).
