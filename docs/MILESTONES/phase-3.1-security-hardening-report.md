# Phase 3.1 — Privacy Enforcement Hardening, Reindex Authorization & Provider Endpoint Security

## Metadata
- **Milestone**: Phase 3.1 — Privacy Enforcement Hardening, Reindex Authorization & Provider Endpoint Security
- **Repository**: `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch**: `main`
- **Starting commit SHA**: `13362daae9fc900a9b1b4c9d2c0f5fd7700ae8cb`
- **CI-verified implementation SHA**: `27da973617dd14143c6cc4c06616757cba62da01`
- **GitHub Actions CI run**: https://github.com/aradkj/AI-Customer-Support/actions/runs/51968360265 — **`completed / success`**
  - `Frontend (Typecheck & Build)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51968360265/job/160677325393))
  - `Validate Docker Compose`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51968360265/job/160677325592))
  - `PostgreSQL Migrations & RLS Integration Tests`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51968360265/job/160677325638))
  - `Backend (Lint, Migrations, Tests)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51968360265/job/160677325689))

## Security Findings Fixed
1. **Fail-Closed Document Classification (`reindex.py`, `schemas.py`)**:
   - **Before**: Both `ReindexRequest.classification` and `EmbeddingReindexService.run_reindex(..., classification=...)` defaulted to `DataClassification.INTERNAL`, silently upgrading unclassified content.
   - **After**: Both default strictly to `None`. Under `HYBRID_WITH_DATA_RESTRICTIONS`, missing, `CONFIDENTIAL`, or `RESTRICTED` classification fails closed (`POLICY_REJECTED`) before any provider call. Under `LOCAL_ONLY`, cloud providers are always blocked.
2. **Organization Provider & Model Allowlist Enforcement (`reindex.py`)**:
   - **Before**: Reindexing checked only provider existence and embedding capability—not enabled/configured state or organization allowlists.
   - **After**: Enforced inside `EmbeddingReindexService.run_reindex()` (covering BOTH API and direct service calls): provider exists, configured, enabled in `ProviderRegistry`, supports `AICapability.EMBEDDING`, in `config.allowed_providers_json`, target model permitted by `config.allowed_models_json` (when non-empty), valid dimensions (`1..4096`), and data-transfer policy compliance.
3. **Reindex Transaction, Validation & Audit Hardening (`reindex.py`)**:
   - Persists `EmbeddingReindexJob` in its own committed transaction **before** embedding batches so rollback never erases failure history.
   - Snapshots chunk metadata before batching so rollbacks never trigger RLS lazy-load errors.
   - Validates returned vector count, exact dimensions, and finiteness per batch via `validate_vectors(...)` before inserting.
   - Records structured audit events: `ai_reindex.authz_denied`, `ai_reindex.policy_rejected`, `ai_reindex.requested`, `ai_reindex.succeeded`, `ai_reindex.failed` (no document text, vectors, or secrets).
   - Preserves existing valid embedding spaces untouched on success and failure.
4. **Provider Endpoint SSRF Hardening (`contracts.py`, `openai_compatible.py`)**:
   - Blocks `is_private`, `is_loopback`, `is_link_local`, `is_reserved`, `is_multicast`, `is_unspecified`, AND unwraps IPv4-mapped IPv6 (`ip.ipv4_mapped`).
   - Adds optional preflight DNS resolution (`resolve_dns=True`) rejecting any hostname resolving to a prohibited IP or failing resolution.
   - Adds optional explicit `allowed_hostnames` allowlist forwarded through `OpenAICompatibleProvider`.
   - **Residual limitation documented**: Preflight DNS resolution reduces SSRF risk but does not alone eliminate DNS-rebinding/TOCTOU risks at connect time without transport-layer IP pinning.

## Changed Files
- `backend/app/ai/contracts.py`
- `backend/app/ai/adapters/openai_compatible.py`
- `backend/app/modules/providers/schemas.py`
- `backend/app/modules/providers/reindex.py`
- `backend/tests/security/test_phase3_1_hardening.py`
- `docs/DECISIONS/ADR-0011-hybrid-provider-routing-and-privacy.md`
- `docs/MILESTONES/phase-3.1-security-hardening-report.md`
- `docs/ROADMAP.md`

## Local Verification Results
- **Ruff lint & format**: Passed (`0` issues; 99 files clean).
- **Pytest (SQLite)**: `68 passed, 5 skipped` (5 PostgreSQL-only tests executed in CI under non-superuser `app_runtime`).
- **Coverage**: **85%** total (`ai/contracts.py`: **96%**, `providers/reindex.py`: **95%**).

## Remaining Limitations
- Preflight DNS resolution is vulnerable to DNS-rebinding TOCTOU unless paired with connect-time IP pinning or an explicit hostname allowlist.
- Reindexing executes synchronously in bounded per-batch transactions (no distributed worker queue yet).
- No live cloud verification (`OPENAI_API_KEY` not configured); no local Ollama embedding model pulled yet.
