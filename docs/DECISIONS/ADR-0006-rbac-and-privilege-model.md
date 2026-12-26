# ADR-0006: RBAC Model and Privilege Separation

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

Users may belong to multiple organizations with different responsibilities, while platform administration must remain separate from tenant memberships.

## Decision

- Separate `PlatformRole` (`platform_admin`, `user`) from `OrgRole` (`owner`, `org_admin`, `supervisor`, `support_agent`, `viewer`).
- Centralize permissions in `app/modules/organizations/permissions.py` (`Permission` enum + `ROLE_PERMISSIONS` + `ROLE_RANK`).
- Enforce authorization via FastAPI dependencies (`require_org_permission`) and service-layer checks (`can_manage_role`, `can_assign_role`).
- Prevent direct `owner` assignment or self-role modification; require explicit `transfer-ownership` with last-owner protection.

## Consequences

- A user who is `owner` in Organization A has zero implicit privileges in Organization B.
- Privilege escalation paths are structurally blocked and covered by automated security tests.
