# Phase 3 — Hybrid AI Provider System, Intelligent Model Routing & Privacy Enforcement

## Metadata
- **Milestone**: Phase 3 — Hybrid AI Provider System & Intelligent Model Routing
- **Repository**: `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch**: `main`
- **Starting commit SHA**: `8371baae1c3022108a4b7dc4b989aeb69802a433`
- **CI-verified implementation SHA**: `a57da8dc2a5ae3b1fd125f26235d66dd34e182ad`
- **GitHub Actions CI run**: https://github.com/aradkj/AI-Customer-Support/actions/runs/51966653195 — **`completed / success`**
  - `Validate Docker Compose`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51966653195/job/160671858818))
  - `PostgreSQL Migrations & RLS Integration Tests`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51966653195/job/160671858919)) — verified `FORCE RLS` on all 3 new Phase 3 tables under non-superuser `app_runtime` (70/70 passing).
  - `Backend (Lint, Migrations, Tests)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51966653195/job/160671858964))
  - `Frontend (Typecheck & Build)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51966653195/job/160671859066))

## Executive Summary
Phase 3 delivers a unified, vendor-neutral hybrid AI provider infrastructure supporting local **Ollama** and **OpenAI-compatible cloud** adapters, a thread-safe provider registry with cached health monitoring, deterministic privacy-enforced model routing (re-checking `DataTransferPolicy` + `DataClassification` on every primary and fallback dispatch), honest AI usage/cost tracking, controlled non-destructive embedding reindexing, and PostgreSQL `FORCE ROW LEVEL SECURITY` on all 3 new tenant-owned tables.

## Architecture & Module Changes
- `backend/app/ai/contracts.py`: Typed `ChatRequest`, `ChatResponse`, `UsageMetadata`, `ModelDescriptor`, `ProviderHealth`, `ProviderCapabilities`, `ProviderError`, and SSRF-safe `validate_provider_base_url`.
- `backend/app/ai/adapters/ollama.py`: `OllamaProvider` implementing chat (`POST /api/chat`), embeddings (reusing Phase 2 `OllamaEmbeddingProvider`), model discovery (`GET /api/tags`), and health checks.
- `backend/app/ai/adapters/openai_compatible.py`: Independent `OpenAICompatibleProvider` targeting OpenAI-compatible chat/embedding/models APIs (disabled honestly when `OPENAI_API_KEY` is empty; never logs keys or prompts).
- `backend/app/modules/providers/registry.py`: Thread-safe `ProviderRegistry` with bounded-TTL cached health checks, capability filtering, and discovery.
- `backend/app/modules/providers/models.py`: `OrganizationAIConfig`, `AIUsageEvent`, `EmbeddingReindexJob`.
- `backend/app/modules/providers/router_service.py`: `ModelRouterService` + `evaluate_cloud_transfer` enforcing `LOCAL_ONLY`, `CLOUD_ALLOWED`, and fail-closed `HYBRID_WITH_DATA_RESTRICTIONS` across every candidate and retry/fallback step.
- `backend/app/modules/providers/reindex.py`: `EmbeddingReindexService` adding target model embeddings without deleting prior valid vectors.
- `backend/app/modules/providers/router.py`:
  - Platform admin endpoints (`/api/v1/admin/providers*`) gated by `require_platform_admin`.
  - Org AI config (`/api/v1/organizations/{org_id}/ai/config`), route preview (`.../route-preview`), usage ledger (`.../usage`), embedding compatibility (`.../embedding-status`), and controlled reindexing (`.../reindex`, `.../reindex-jobs`).
- `backend/alembic/versions/0004_phase3_providers_routing_usage.py`: Creates all 3 new tables with constraints, indexes, and PostgreSQL `FORCE ROW LEVEL SECURITY`.

## Dependencies Introduced
- **None** — built cleanly on existing `httpx`, `pydantic`, `sqlalchemy`, `alembic`, and `fastapi`.

## Live Local Ollama Verification Evidence
- **Provider**: `ollama` (`http://localhost:11434`)
- **Health check**: `healthy` (`91.39ms`, `Ollama reachable.`)
- **Discovered models**: `ornith:latest`, `mimo:latest`, `dirty:latest`, `qwen3.5:9b`, `qwen2.5:7b-instruct` (all explicitly classified as `['chat']`).
- **Cloud API calls in CI**: None (tested deterministically with HTTP mocks).
- **Dedicated embedding model**: None pulled locally (`nomic-embed-text` not installed yet).

## Local Verification Results
- **Ruff lint & format**: Passed (`0` issues across all Phase 0–3 files after removing 1 unused import and combining 2 `with` statements in tests).
- **Alembic round-trip (SQLite)**: Passed (`0001` → `0002` → `0003` → `0004` → `base` → `head`).
- **Pytest (SQLite)**: `65 passed, 5 skipped` (5 PostgreSQL-only tests executed in CI under non-superuser `app_runtime`).
- **Coverage**: **85%** total across `backend/app` (3,820 statements; `ai/contracts.py` 99%, `providers/router_service.py` 89%, `main.py` 99%, `core/errors.py` 100%).

## Remaining Limitations (Accepted for Phase 3)
- Streaming chat completion is not enabled yet (adapter interface reserves `streaming_chat` flag honestly as `False`).
- Cloud adapter is tested with HTTP mocks; live cloud verification requires configured `OPENAI_API_KEY`.
- Local Ollama has chat models only; pull `nomic-embed-text` for live local embeddings.
- In-memory provider health cache is per-process.
