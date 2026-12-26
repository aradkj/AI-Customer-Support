# Phase 1.1 — Atomic Refresh Token Rotation & Concurrency Security Hardening

## Metadata
- **Milestone**: Phase 1.1 — Atomic Refresh Token Rotation & Concurrency Security Hardening
- **Repository**: `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch**: `main`
- **Starting commit SHA**: `7310b460b1f8ef1cb07a6440d09d8efad69db560`
- **CI-verified implementation SHA**: `ae9a3db7d726a911e9f5c4414b29a5ece69d032b`
- **GitHub Actions CI run**: https://github.com/aradkj/AI-Customer-Support/actions/runs/51956720074 — **`completed / success`**
  - `Frontend (Typecheck & Build)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51956720074/job/160640608153))
  - `PostgreSQL Migrations & RLS Integration Tests`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51956720074/job/160640608511)) — verified both synchronized PostgreSQL concurrency tests and `FORCE RLS` under non-superuser `app_runtime`!
  - `Validate Docker Compose`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51956720074/job/160640608539))
  - `Backend (Lint, Migrations, Tests)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51956720074/job/160640608634))

## Root Cause
In Phase 1, `AuthService.refresh()` performed a non-atomic read-check-write:
1. `SELECT` refresh token by hash.
2. Check `stored.revoked_at is not None` in Python.
3. Insert a replacement token and set `revoked_at` in Python.
4. `COMMIT`.

Under concurrent requests across multiple sessions/workers, two transactions could both read `revoked_at IS NULL` before either committed, causing both to issue active replacement tokens in the same `family_id`.

## Atomic Consumption Fix
In [service.py](file:///c:/AI/AI-Customer-Support/backend/app/modules/auth/service.py):
- `AuthService.refresh()` now executes an atomic database-level conditional `UPDATE`:
  ```sql
  UPDATE refresh_tokens
  SET revoked_at = :now
  WHERE id = :id AND revoked_at IS NULL AND expires_at > :now
  ```
  with `.execution_options(synchronize_session=False)` to avoid SQLAlchemy's in-memory naive/aware comparison issue on SQLite.
- Only when `rowcount == 1` (and the user is confirmed `active`) is a single replacement token inserted and `replaced_by_token_id` updated within the **same transaction**.
- Under PostgreSQL `READ COMMITTED`, a competing transaction blocks on the row lock held by the winner and re-evaluates the `WHERE` predicate after the winner commits, observing `rowcount == 0`.
- When `rowcount != 1`:
  - Re-reads the row with `populate_existing=True`.
  - If unrevoked and expired, marks it revoked and raises `UnauthorizedError(code="refresh_token_expired")` without issuing a replacement or triggering false replay.
  - Otherwise (sequential or concurrent replay), calls `_revoke_family()`—which revokes **every** active token in the family, including the winner's freshly committed replacement—records `auth.refresh_replay_detected` (`DENIED`), commits, and raises `UnauthorizedError(code="refresh_token_reused")`.
- If the transaction crashes or rolls back before commit, no replacement token is persisted and the original token remains unrevoked.
- **No schema migration required**: existing `token_hash UNIQUE`, `family_id` index, and `revoked_at` column provide full support.

## Concurrency & Regression Tests Added
- [test_refresh_token_atomic.py](file:///c:/AI/AI-Customer-Support/backend/tests/unit/test_refresh_token_atomic.py):
  - Single-use rotation preserves `family_id` and records `replaced_by_token_id`.
  - Expired tokens return `refresh_token_expired` and create no replacement.
  - Suspended/inactive accounts return `account_inactive` and revoke the family.
  - Simulated crash mid-rotation rolls back cleanly with no partial replacement and leaves the original token usable once.
- [test_refresh_concurrency_pg.py](file:///c:/AI/AI-Customer-Support/backend/tests/security/test_refresh_concurrency_pg.py) *(runs on live `pgvector/pgvector:pg16` with non-superuser `app_runtime` role in CI)*:
  - `test_concurrent_refresh_allows_at_most_one_winner_and_revokes_family`: synchronized `threading.Barrier(2)` across independent SQLAlchemy sessions; verifies exactly 1 winner, 1 `refresh_token_reused` loser, 0 active tokens remaining, exactly 2 rows in family (no branching), audit events for both rotation and replay, and winner's replacement is rejected after the race.
  - `test_concurrent_refresh_and_logout_leave_no_active_tokens`: synchronized `refresh` vs `logout`; verifies 0 active tokens remain regardless of lock winner.

## Local Verification Results
- **Ruff lint & format**: Passed (`0` issues; 58 files formatted).
- **Pytest (SQLite)**: `43 passed, 3 skipped` (`test_postgres_rls.py` + 2 PostgreSQL concurrency tests in `test_refresh_concurrency_pg.py` explicitly skipped locally; executed in CI).
- **Coverage**: **93%** total across `backend/app` (`auth/service.py` at **95%**).

## Known Limitations (Unchanged from Phase 1)
- Stateless HS256 access tokens (30-min TTL) are not revoked server-side before expiry.
- In-memory rate limiter is single-process only (swap in Redis-backed `RateLimiter` for multi-replica production).
