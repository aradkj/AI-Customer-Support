# Phase 1 — Core Backend & Organization Management

## Metadata
- **Milestone**: Phase 1 — Core Backend & Organization Management
- **Repository**: `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch**: `main`
- **Workspace**: `C:\AI\AI-Customer-Support` *(prompt referenced `C:\AI\customer-support`; verified exact repo and HEAD in active workspace)*
- **Starting commit SHA**: `af8ae2970e946aef56c44ed17a0b928685417240`
- **CI-verified Phase 1 implementation SHA**: `11e0f6c44ca8c76535ad7730dd544215bf0e0384`
- **GitHub Actions CI run**: https://github.com/aradkj/AI-Customer-Support/actions/runs/51955405737 — **`completed / success`**
  - `Backend (Lint, Migrations, Tests)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51955405737/job/160636488650))
  - `Validate Docker Compose`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51955405737/job/160636488940))
  - `PostgreSQL Migrations & RLS Integration Tests`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51955405737/job/160636489014)) — ran full suite under non-superuser `app_runtime` role against `pgvector/pgvector:pg16` with `FORCE ROW LEVEL SECURITY` enabled!
  - `Frontend (Typecheck & Build)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51955405737/job/160636489036))

## Real PostgreSQL RLS Defects Caught & Fixed via CI
1. Docker's default `POSTGRES_USER` (`support`) has `SUPERUSER` privilege, which bypasses `FORCE ROW LEVEL SECURITY`. CI now creates a `NOSUPERUSER NOBYPASSRLS` role (`app_runtime`) and runs the full test suite as `app_runtime`.
2. Pre-insert slug uniqueness check in `OrganizationService.create_organization` now binds `bypass_rls=True` before the query so duplicate slugs return `409 Conflict` under non-superuser RLS.
3. Direct `OrganizationInvitation` queries in `test_invitations_api.py` now bind `app.current_org_id` explicitly before querying under RLS.
4. Removed 11 redundant post-commit `session.refresh(...)` calls in `OrganizationService` (replacing with pre-commit `session.flush()` and relying on `expire_on_commit=False`) because `COMMIT` clears transaction-local `app.current_org_id` and caused `InvalidRequestError: Could not refresh instance` under `FORCE ROW LEVEL SECURITY`.

## Architecture Decisions Added
- [ADR-0005](../DECISIONS/ADR-0005-authentication-and-token-lifecycle.md) — `scrypt` password hashing, short-lived JWT access tokens, SHA-256 hashed rotating refresh tokens with family-based replay detection, honest `EmailSender` interface.
- [ADR-0006](../DECISIONS/ADR-0006-rbac-and-privilege-model.md) — Separate `PlatformRole` and `OrgRole`, centralized permission matrix, rank/assignment guards, ownership transfer + last-owner protection.
- [ADR-0007](../DECISIONS/ADR-0007-multi-tenant-isolation-and-rls.md) — Dual-layer isolation (DB-verified `OrgAccessContext` + PostgreSQL `FORCE ROW LEVEL SECURITY` with transaction-local `set_config(..., true)`).
- [ADR-0008](../DECISIONS/ADR-0008-data-transfer-policy-enforcement.md) — Fail-closed typed `DataTransferPolicyEvaluator` for `LOCAL_ONLY`, `CLOUD_ALLOWED`, and `HYBRID_WITH_DATA_RESTRICTIONS`.

## Implemented Functionality
- **Database Models & Migration (`0002_phase1_core_tenant_auth`)**:
  - `users`, `refresh_tokens`, `organizations`, `organization_memberships`, `organization_invitations`, `audit_events`
  - Unique constraints (`email`, `slug`, `token_hash`, `(organization_id, user_id)`), check constraints (`status`, `data_transfer_policy`), tenant-scoped indexes, and PostgreSQL `FORCE ROW LEVEL SECURITY` policies.
- **Authentication (`app/modules/auth/`)**:
  - Register, login (constant-time dummy verify on missing users to reduce enumeration), refresh with rotation & replay-family revocation, logout, profile update, password change (revokes all refresh tokens), active account enforcement, rate limiting on auth endpoints.
- **RBAC (`app/modules/organizations/permissions.py`)**:
  - Roles: `owner`, `org_admin`, `supervisor`, `support_agent`, `viewer` (distinct from `PlatformRole.PLATFORM_ADMIN`).
  - Enforced via `require_org_permission` dependency and service-layer rank/escalation checks.
- **Data-Transfer Policies (`app/modules/organizations/policy.py`)**:
  - Typed `DataTransferPolicyConfig`, `DataTransferDecision`, `parse_policy_config`, `DataTransferPolicyEvaluator`.
  - Protected keys cannot be patched via generic organization settings; changes emit audited `organization.policy_updated` events.
- **Audit Logging (`app/modules/audit/`)**:
  - Centralized `AuditService` with recursive secret-key redaction, `request_id` correlation, transactional writes for business mutations, best-effort commits for failed login/access-denied events, and org-scoped paginated query endpoint.
- **Organizations, Memberships, Invitations (`app/modules/organizations/`)**:
  - Full lifecycle CRUD, deactivate/reactivate, member list/get/role update/suspend/revoke, safe ownership transfer with last-owner protection, hashed-token invitations with expiration, revocation, email-mismatch rejection, and honest unconfigured email fallback (`email_sent: false`).

## Dependencies Introduced & Justification
- `PyJWT>=2.9.0` — Standard, pure-Python JWT signing and validation for short-lived access tokens.
- `email-validator>=2.2.0` — RFC-compliant `EmailStr` validation in Pydantic v2 schemas.
- Password hashing and opaque token generation use Python stdlib (`hashlib.scrypt`, `hmac`, `secrets`, `hashlib.sha256`).

## RBAC Permission Matrix (Summary)
| Permission | viewer | support_agent | supervisor | org_admin | owner |
| --- | :---: | :---: | :---: | :---: | :---: |
| `org:read`, `policy:read`, `member:read` | Yes | Yes | Yes | Yes | Yes |
| `invitation:read`, `audit:read` | No | No | Yes | Yes | Yes |
| `org:update`, `policy:update`, `member:update_role`, `member:suspend`, `member:revoke`, `invitation:create`, `invitation:revoke` | No | No | No | Yes | Yes |
| `org:deactivate`, `org:reactivate`, `org:transfer_ownership` | No | No | No | No | Yes |

## Local Verification Results
- **Ruff lint & format**: Passed (`0` issues; 58 files formatted).
- **Alembic round-trip (SQLite)**: Passed (`upgrade head` → `downgrade base` → `upgrade head`).
- **Pytest (SQLite)**: `39 passed, 1 skipped` (`test_postgres_rls.py` explicitly skipped locally; configured to run against live `pgvector/pgvector:pg16` in GitHub Actions CI).
- **Coverage**: **93%** total across `backend/app` (1345 statements, 95 missed).
- **Security-critical coverage**: `organizations/dependencies.py` 100%, `organizations/permissions.py` 100%, `organizations/policy.py` 96%, `audit/service.py` 95%, `auth/router.py` 95%, `core/security.py` 92%.

## Security Review Findings
- **Critical / High**: None unresolved.
- **Medium (documented, deferred appropriately)**:
  - In-memory sliding-window rate limiter (`InMemoryRateLimiter`) is single-process only; Phase 7/production multi-replica deployments should swap in a Redis-backed implementation using the existing `RateLimiter` protocol.
  - Access tokens are stateless HS256 JWTs with 30-min TTL; revoking an already-issued access token before expiry requires a short-TTL revocation list or introspection if mandated later.
  - `UnconfiguredEmailSender` returns `email_sent: false` and exposes the invitation token in the create response so workflows remain testable without SMTP; when an email provider is configured in production, switch to out-of-band email delivery only.

## Known Limitations & Infrastructure Notes
- Local `docker`, `psql`/`postgres`, and `redis-server` are not installed; PostgreSQL RLS and migrations are verified via the **`postgres-integration`** GitHub Actions job using `pgvector/pgvector:pg16`.
- Phase 1 commit/push and live CI job results are verified in the next step and recorded in `ROADMAP.md`.
