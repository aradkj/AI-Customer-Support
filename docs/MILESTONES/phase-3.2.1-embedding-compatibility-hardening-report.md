# Phase 3.2.1 — Fail-Closed Embedding Model Compatibility & Provider Identity Verification

## Metadata
- **Milestone**: Phase 3.2.1 — Fail-Closed Embedding Model Compatibility & Provider Identity Verification
- **Repository**: `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch**: `main`
- **Starting commit SHA**: `59182c54f2307b26b55bf26351a043841688bc32`
- **CI-verified implementation SHA**: `a6c9e610d845f6009407e48b5a9654740a1a791b`
- **GitHub Actions CI run**: https://github.com/aradkj/AI-Customer-Support/actions/runs/51969942899 — **`completed / success`**
  - `Frontend (Typecheck & Build)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51969942899/job/160682303279))
  - `Backend (Lint, Migrations, Tests)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51969942899/job/160682303556))
  - `PostgreSQL Migrations & RLS Integration Tests`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51969942899/job/160682303599))
  - `Validate Docker Compose`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51969942899/job/160682303697))

## Changes Implemented
1. **Fail-Closed Model Metadata Enforcement (`backend/app/modules/providers/reindex.py`)**:
   - Unknown model (`ProviderRegistry.get_model(provider_id, model_id) is None`) is now **rejected before dispatch** (`model_not_found`, 404, audited `ai_reindex.authz_denied`, no running job created).
   - Missing `AICapability.EMBEDDING` on the model descriptor is rejected before dispatch (`capability_unsupported`, 400).
   - Unknown `embedding_dimensions=None` is rejected before dispatch (`invalid_request`, 400, explicit "unverified" message) — never assumed or invented.
   - Dimension mismatch is rejected before dispatch (`invalid_request`, 400).
   - Provider ownership mismatch is rejected before dispatch.
2. **Truthful `EmbeddingIdentity` Verification (`backend/app/ai/embeddings.py`, `openai_compatible.py`)**:
   - Extended `EmbeddingIdentity` with backward-compatible fields: `identity_verified: bool = False`, `identity_source: str = "request_declared"`, `reported_model: str | None = None`.
   - `OpenAICompatibleProvider.embed()` extracts `payload.get("model")`, verifies exact match (rejects mismatch as `INVALID_RESPONSE`), marks `identity_verified=True` only when reported by the provider, and honestly marks absent model metadata as `identity_verified=False`.
   - `OllamaEmbeddingProvider.embed_texts()` extracts `data.get("model")`, accepts exact match or `:latest` tag for untagged requests, rejects mismatch (`model_identity_mismatch`), and marks absent metadata as `identity_verified=False`.
   - `EmbeddingReindexService.run_reindex()` requires `embed_result.identity.identity_verified is True` AND exact `(provider, model, dimensions)` match before persisting any vector batch.
3. **Exact Hostname Check Fix (`backend/app/ai/adapters/openai_compatible.py`)**:
   - Replaced loose `.startswith("https://api.openai.com")` exemption with exact `urlparse` scheme (`https`), hostname (`api.openai.com`), and no-embedded-credentials check.
4. **Tests Added & Updated**:
   - [test_phase3_2_1_fail_closed_compat.py](file:///c:/AI/AI-Customer-Support/backend/tests/security/test_phase3_2_1_fail_closed_compat.py): hostname-prefix spoof (`api.openai.com.evil.example`), OpenAI & Ollama model identity verification/mismatch/missing metadata, unknown model rejected (0 calls, no job), unknown dimensions rejected (0 calls, no job), unverified response identity fails job and preserves existing embeddings.
   - Updated mock providers in `test_providers_and_reindex_api.py`, `test_phase3_1_hardening.py`, and `test_phase3_2_compat_and_endpoint.py` to register explicit `ModelDescriptor`s and verified identities.

## Local Verification Results
- **Ruff lint & format**: Passed (`0` issues; 101 files clean).
- **Pytest (SQLite)**: `73 passed, 5 skipped` (5 PostgreSQL-only tests executed in CI under non-superuser `app_runtime`).
- **Coverage**: **86%** total across `backend/app` (`ai/embeddings.py`: **89%**, `ai/contracts.py`: **96%**, `providers/reindex.py`: **95%**).

## Remaining Limitations
- Batch-level commits in `EmbeddingReindexService` commit each validated batch independently; a failure on batch N preserves batches 1..N-1 (valid) and marks the job `failed` with accurate `processed_chunks`/`failed_chunks`. Retrying skips already-indexed chunk IDs without duplicating vectors.
- Preflight DNS validation does not replace connect-time IP pinning; platform-controlled `allowed_hostnames` + `follow_redirects=False` remains the primary SSRF mitigation.
- Phase 3 family (3, 3.1, 3.2, 3.2.1) is ready for formal closure once CI verifies this commit.
