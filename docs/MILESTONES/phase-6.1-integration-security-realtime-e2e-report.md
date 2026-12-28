# Phase 6.1 Milestone Report — Integration Security, True Realtime SSE & End-to-End Platform Completion

## Metadata

- **Milestone:** Phase 6.1 — Integration Security, True Realtime SSE & End-to-End Platform Completion
- **Repository:** `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch:** `main`
- **Starting HEAD:** `50ec4665ec1a63307d4fa72acf8f4c6a86b7a30b`
- **Main Implementation SHA:** `c87a70f7f8e911029ffccc73e4971d8afcbd9c9f`
- **Verified Implementation HEAD (incl. E2E fixes):** `a14c2b894a53bbe81976aabe658ebd7e1a071a13`
- **CI Run (5/5 passed):** `52323587566` — https://github.com/aradkj/AI-Customer-Support/actions/runs/52323587566
- **Architecture:** Modular Monolith + single-agent **LangGraph** workflow + React 18 / TypeScript / Vite 6

## Summary of Hardening & Completions

### 1. Connection-Level SSRF Remediation (`security.py`, `service.py`)
- Implemented `resolve_and_validate_outbound_webhook_url()` validating scheme (`https`/`http`), credentials, port, trailing-dot hostnames, IPv4, IPv6, IPv4-mapped IPv6, and **every** resolved A/AAAA record.
- Implemented `PinnedIPNetworkBackend` (`httpcore.NetworkBackend`) and `create_pinned_http_client()` so HTTPX connects directly to a pre-validated IP literal (eliminating the second uncontrolled DNS lookup / DNS-rebinding TOCTOU window) while preserving original hostname for TLS SNI and certificate verification, with `follow_redirects=False` and `trust_env=False`.

### 2. Inbound Webhook Hardening & Secret Encryption (`security.py`, `service.py`, `router.py`, `0009_phase6_1_webhook_retries`)
- Enforced streaming byte-limit checks on `/inbound` (`webhook_max_body_bytes = 262144` / 256 KiB) **before** buffering the full request body, returning HTTP `413 webhook_payload_too_large`.
- Enforced header max lengths (`256`), timestamp skew (±300s), constant-time HMAC-SHA256 verification, disabled-integration rejection (`409 integration_disabled`), strict JSON object + `event_type` validation, and atomic replay-nonce uniqueness (no nonce persisted on malformed payloads).
- Raised minimum signing-secret length from 8 to **32 characters** with CSPRNG `generate_webhook_secret()`.
- Added stdlib Encrypt-then-MAC (`v1:<nonce>:<ct>:<tag>`) secret-at-rest envelope (`signing_secret_encrypted`) derived from `WEBHOOK_ENCRYPTION_KEY` (falling back to domain-separated `SECRET_KEY`); plaintext secrets are never returned on read and shown only once on rotation (`POST .../rotate-secret`).
- Added `prune_expired_nonces()` retention helper.

### 3. True Streaming SSE & Protocol-Based Event Bus (`events/bus.py`, `events/router.py`)
- Replaced snapshot-only SSE with a genuine streaming endpoint supporting `Last-Event-ID` / `after_seq` replay, periodic heartbeats, bounded per-subscriber queues with drop-oldest backpressure, disconnect/cancellation cleanup, and server-side internal-event filtering (`is_internal_only`).
- Kept `?once=true` for deterministic snapshot tests.
- Wired real domain events (`ticket.created`, `ticket.internal_note_added` with `is_internal_only=True`, replies) from `TicketService`.
- Explicitly documented that `InMemoryEventBus` is process-local (single worker/replica); the `EventBus` protocol allows swapping in Redis Pub/Sub/Streams for multi-replica deployments without changing business modules.

### 4. Reliable Webhook Delivery & Retries (`0009_phase6_1_webhook_retries`)
- Added `max_attempts`, `next_retry_at`, `delivered_at`, and `updated_at` on `webhook_deliveries`.
- Implemented `retry_delivery()` with exponential backoff + jitter and **atomic conditional claiming** (`status='failed' AND attempts < max_attempts`) preventing concurrent double-delivery.
- Completed `IntegrationsPage.tsx` with create, enable/disable toggle, secret rotation (one-time display), test-event dispatch, delivery history table with retry button, honest SSRF-only health wording, and delete confirmation.

### 5. Automated Playwright Browser E2E (`frontend/e2e/platform.spec.ts`)
- Added real Chromium Playwright E2E coverage wired into GitHub Actions (`Browser E2E (Playwright)`) against live FastAPI + live Vite covering: Auth & two-org switching isolation, Customer Support Chat handoff, Operator Inbox internal-note privacy vs customer portal, Integrations (`reference_echo` create, test event, disable), and Persian RTL (`dir="rtl"`).
- **Real bugs caught & fixed by Playwright E2E:**
  - `ce2e695a8ae8f6f63308216d8618a5fee6359a28`: `POST /api/v1/auth/register` returns `UserProfile`, not tokens; updated `client.ts` & `AuthOrgContext.register()` to call `api.login()` after `api.register()`.
  - `a3c93aea9316c1dec985a037f49c3744a08ffdf5`: `GET /api/v1/organizations` returns `{ items, total }` paginated envelope, not a bare array; unwrapped in `client.ts` & `AuthOrgContext.refreshOrgs()`.
- **E2E test stabilization commits:** `777bc9c`, `968b9b4`, `ed64d20`, `94ab038`, `a14c2b8` (explicitly selecting Org One before creating ticket since `list_accessible_organizations` orders by `created_at DESC`).

## Verification Results

### Local Verification
- **Frontend strict TypeScript & Vite build:** passed (`188.75 kB`, `399ms`).
- **Backend Ruff format & lint:** `148 files already formatted`, `All checks passed!`.
- **SQLite Alembic round-trip (`0001`–`0009`):** passed.
- **Full SQLite Pytest suite:** `124 passed, 9 skipped (PG-only), 0 failed` in `58.49s` (**87% total coverage**).

### GitHub Actions CI (`52323587566` on `a14c2b894a53bbe81976aabe658ebd7e1a071a13`)
| Job ID | Job Name | Status | Conclusion |
| --- | --- | --- | --- |
| `161824239345` | Backend (Lint, Migrations, Tests) | completed | **success** |
| `161824239725` | PostgreSQL Migrations & RLS Integration Tests | completed | **success** |
| `161824239766` | Validate Docker Compose | completed | **success** |
| `161824239797` | Frontend (Typecheck & Build) | completed | **success** |
| `161824240266` | Browser E2E (Playwright) | completed | **success** |

## Remaining Limitations & Deployment Requirements
- `InMemoryEventBus` is single-worker/process-local; multi-replica deployments must attach a shared `EventBus` implementation (e.g. Redis Pub/Sub/Streams).
- Production deployments should configure a dedicated rotated `WEBHOOK_ENCRYPTION_KEY` via KMS/secrets manager.
- Live external third-party webhook credentials are not configured in CI; outbound delivery & retries are verified deterministically.
