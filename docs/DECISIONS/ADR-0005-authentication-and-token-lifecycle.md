# ADR-0005: Authentication and Refresh Token Lifecycle

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

The platform requires secure multi-tenant authentication with password login, short-lived API access tokens, long-lived session renewal, replay detection, logout, and password change invalidation.

## Decision

1. **Password Hashing**: Use Python stdlib `hashlib.scrypt` (`n=16384, r=8, p=1, dklen=64`) with unique 16-byte random salts, constant-time `hmac.compare_digest`, and a versioned string format (`scrypt$n$r$p$salt$dk`). Zero native wheel risk on Python 3.15.
2. **Access Tokens**: Short-lived signed JWTs (`PyJWT`, configurable algorithm/expiry, default 30 min) carrying `sub`, `role` (`platform_role`), `type="access"`, `jti`, `iat`, `exp`.
3. **Refresh Tokens**: Cryptographically random opaque tokens stored only as SHA-256 hex digests in `refresh_tokens`, grouped by `family_id`. Every refresh rotates the token and revokes the previous one. Reuse of a revoked token triggers **replay detection** and revokes the entire `family_id`.
4. **Non-Enumeration**: Invalid credentials and non-active accounts return identical 401 errors after running a dummy scrypt check.
5. **Email Delivery**: Define `EmailSender` protocol; `UnconfiguredEmailSender` explicitly returns `False` instead of simulating delivery.

## Consequences

- Compromised or replayed refresh tokens invalidate the affected session family immediately.
- Password changes revoke all active refresh tokens for the user.
- Moving to asymmetric JWT signing (RS256/EdDSA) or Argon2 later requires no schema change.
