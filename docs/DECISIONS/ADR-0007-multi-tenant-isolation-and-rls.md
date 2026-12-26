# ADR-0007: Multi-Tenant Isolation and PostgreSQL Row-Level Security

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

Tenant isolation is a critical security requirement across application logic and database connections, especially under connection pooling.

## Decision

Apply defense-in-depth at both layers:
1. **Application Layer**: Every org-scoped endpoint resolves an `OrgAccessContext` via `require_org_permission`, verifying active membership in the database and never trusting a client-supplied `org_id` as authorization. Queries always filter by `organization_id`.
2. **Database Layer (PostgreSQL)**: Enable and `FORCE ROW LEVEL SECURITY` on `organizations`, `organization_memberships`, `organization_invitations`, and `audit_events`. Bind tenant context via transaction-local `set_config('app.current_org_id', :org_id, true)` so pooled connections automatically clear context at commit/rollback.

## Consequences

- Queries executed without tenant context return zero rows on PostgreSQL.
- Stale tenant context cannot leak across pooled connections after transaction completion.
- CI validates RLS policies against a real `pgvector/pgvector:pg16` service container.
