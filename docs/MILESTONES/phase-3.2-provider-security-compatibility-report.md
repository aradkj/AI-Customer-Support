# Phase 3.2 — Enforced Cloud Endpoint Security & Embedding Model Compatibility

## Metadata
- **Milestone**: Phase 3.2 — Enforced Cloud Endpoint Security & Embedding Model Compatibility
- **Repository**: `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch**: `main`
- **Starting commit SHA**: `daefefab084107d7c830b5f68de92dc84b6d90d9`
- **CI-verified implementation SHA**: `84faf08b3005b575687c97fe4e7ce1413d4bb484`
- **GitHub Actions CI run**: https://github.com/aradkj/AI-Customer-Support/actions/runs/51969229872 — **`completed / success`**
  - `Frontend (Typecheck & Build)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51969229872/job/160680049900))
  - `Backend (Lint, Migrations, Tests)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51969229872/job/160680050155))
  - `Validate Docker Compose`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51969229872/job/160680050160))
  - `PostgreSQL Migrations & RLS Integration Tests`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51969229872/job/160680050207))

## Changes Implemented
1. **Enforced Cloud Endpoint Policy by Default (`contracts.py`, `openai_compatible.py`, `config.py`, `main.py`)**:
   - Added `DEFAULT_TRUSTED_CLOUD_HOSTNAMES = frozenset({"api.openai.com"})`.
   - `OpenAICompatibleProvider` now enforces the platform-controlled hostname allowlist by default (rejecting unlisted arbitrary cloud hostnames) and enables preflight DNS validation by default for non-built-in allowlisted hosts.
   - Exposed `OPENAI_ALLOWED_HOSTNAMES` in `Settings` (default `"api.openai.com"`) and wired it in `_build_default_registry`.
   - Local `OllamaProvider` remains on its separate explicitly trusted local path (`allow_private_host=True`).
2. **Redirect Blocking (`openai_compatible.py`)**:
   - Set `follow_redirects=False` on every `httpx.Client` call (`health_check`, `discover_models`, `chat`, `embed`) so HTTP `3xx` responses cannot redirect requests to internal or metadata endpoints.
3. **Residual SSRF Limitation (Explicitly Documented)**:
   - Because `httpx` does not pin a pre-resolved IP while preserving TLS SNI without a custom socket transport, preflight DNS validation reduces exposure but does **not** by itself eliminate DNS-rebinding/TOCTOU risks at connect time. The platform-controlled `allowed_hostnames` allowlist combined with `follow_redirects=False` is the primary mitigation.
4. **Embedding Model Compatibility Contract (`registry.py`, `reindex.py`)**:
   - Added `ProviderRegistry.get_model(provider_id, model_id)` strictly scoped to `provider_id`.
   - `EmbeddingReindexService.run_reindex()` now validates (when model metadata is declared):
     - Model belongs to `target_provider`.
     - Model declares `AICapability.EMBEDDING` (chat-only models rejected before dispatch).
     - Requested `target_dimensions` matches declared `embedding_dimensions` (mismatch rejected before dispatch).
   - After `provider.embed(...)`, validates returned `EmbeddingIdentity` (`provider`, `model`, `dimensions`) and all vector counts/dimensions/finiteness before persisting.
   - Existing valid embedding spaces remain untouched on all failures.

## Changed Files
- `backend/app/ai/contracts.py`
- `backend/app/ai/adapters/openai_compatible.py`
- `backend/app/core/config.py`
- `backend/app/main.py`
- `backend/app/modules/providers/registry.py`
- `backend/app/modules/providers/reindex.py`
- `backend/tests/security/test_phase3_2_compat_and_endpoint.py`
- `docs/MILESTONES/phase-3.2-provider-security-compatibility-report.md`
- `docs/ROADMAP.md`

## Local Verification Results
- **Ruff lint & format**: Passed (`0` issues).
- **Pytest (SQLite)**: `70 passed, 5 skipped` (5 PostgreSQL-only tests executed in CI under non-superuser `app_runtime`).
- **Coverage**: **85%** total across `backend/app` (`ai/contracts.py`: **96%**, `providers/reindex.py`: **95%**).
