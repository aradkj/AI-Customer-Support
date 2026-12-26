# ADR-0008: Organization-Level Data-Transfer Policy Enforcement

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

Phase 3 introduces hybrid local (Ollama) and cloud LLM routing. Routing decisions must respect organization privacy constraints without coupling AI infrastructure to organization ORM models.

## Decision

Implement a typed, fail-closed `DataTransferPolicyEvaluator` in `app/modules/organizations/policy.py` supporting:
- `LOCAL_ONLY`: Prohibits all external cloud transmission.
- `CLOUD_ALLOWED`: Permits cloud transmission unless blocked by a platform-level constraint.
- `HYBRID_WITH_DATA_RESTRICTIONS`: Evaluates payload `DataCategory` tags against configured restricted categories and optional `allow_redacted_cloud_fallback`.

Missing, invalid, or empty hybrid configurations always fail closed (`allow_cloud=False`).

## Consequences

- Policy keys (`restricted_data_categories`, `allow_redacted_cloud_fallback`) can only be modified through the audited `/policy` endpoint, not generic settings patches.
- Phase 3 provider routers can consume `DataTransferPolicyConfig` / `DataTransferDecision` directly.
