# ADR-0005: Authentication and Refresh Token Lifecycle

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

The platform requires secure multi-tenant authentication with password login, short-lived API access tokens, long-lived session renewal, replay detection, logout, and password change invalidation.

## Decision

1. **Password Hashing**: Use Python stdlib `hashlib.scrypt` (`n=16384, r=8, p=1, dklen=64`) with unique 16-byte random salts, constant-time `hmac.compare_digest`, and a versioned string format (`scrypt$n$r$p$salt$dk`). Zero native wheel risk on Python 3.15.
2. **Access Tokens**: Short-lived signed JWTs (`PyJWT`, configurable algorithm/expiry, default 30 min) carrying `sub`, `role` (`platform_role`), `type="access"`, `jti`, `iat`, `exp`.
3. **Refresh Tokens**: Cryptographically random opaque tokens stored only as SHA-256 hex digests in `refresh_tokens`, grouped by `family_id`. Every refresh atomically consumes the token via a database-level conditional `UPDATE ... SET revoked_at = :now WHERE id = :id AND revoked_at IS NULL AND expires_at > :now` (`synchronize_session=False`) inside a single transaction before inserting any replacement. Under PostgreSQL `READ COMMITTED`, concurrent callers serialize on the row lock and only one transaction can observe `rowcount == 1`. Any losing concurrent or sequential caller detects replay (`rowcount == 0` with `revoked_at IS NOT NULL`) and revokes the entire `family_id`, including the winner's freshly committed replacement.
4. **Non-Enumeration**: Invalid credentials and non-active accounts return identical 401 errors after running a dummy scrypt check.
5. **Email Delivery**: Define `EmailSender` protocol; `UnconfiguredEmailSender` explicitly returns `False` instead of simulating delivery.

## Consequences

- Compromised or replayed refresh tokens invalidate the affected session family immediately.
- Password changes revoke all active refresh tokens for the user.
- Moving to asymmetric JWT signing (RS256/EdDSA) or Argon2 later requires no schema change.
