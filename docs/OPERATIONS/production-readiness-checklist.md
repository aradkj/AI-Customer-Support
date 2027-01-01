# Production Readiness Checklist (Phase 7.3)

| Requirement | Status | Evidence / Notes |
| --- | --- | --- |
| Modular Monolith + single-agent LangGraph preserved | **PASS** | Unchanged across Phases 0–7.3; no multi-agent orchestration introduced. |
| Tenant isolation + PostgreSQL `FORCE RLS` | **PASS** | Verified on `pgvector:pg16` under `app_runtime` & `webhook_worker` (`NOSUPERUSER NOBYPASSRLS`). |
| Least-privilege worker & `SECURITY DEFINER` boundary | **PASS** | Phases 6.2.1–6.2.2.1.3; CI runs real `docs/OPERATIONS/webhook-worker-roles.sql` under bootstrap and `webhook_deployer`. |
| Fair >100-tenant round-robin scheduling | **PASS** | `0012_phase6_2_2_fair_scheduler` + 115-org starvation test & 2-worker concurrency test. |
| Multi-replica Redis Streams EventBus & atomic replay handoff | **PASS** | Phases 7.2–7.2.4; Lua atomic publish & snapshot handoff, initial cursor `0` retention, per-org sequencing parity, verified on live `redis:7-alpine` in CI. |
| Versioned SSE replay contract (`once=true` & streaming) | **PASS** | 6-state `ReplayStatus` contract, strict int64/length-capped `Last-Event-ID`, `resync_required` wire control event. |
| Canonical PostgreSQL-native RLS & schema catalog | **PASS** | Phases 7.2.5–7.2.5.2; committed [expected_rls_catalog.json](file:///c:/AI/AI-Customer-Support/docs/OPERATIONS/expected_rls_catalog.json) (`SHA-256: f878eafb...81423`, `phase7.2.5-pg16-v1`, 25 tables) unconditionally hard-verified in CI with zero legacy warnings. |
| PostgreSQL 16 `pg_dump` / `pg_restore` + bidirectional drill | **PASS** | Real `pwsh` drill executed in CI against `pgvector:pg16` + `postgresql-client-16`: positive strict drill + **38 negative/adversarial checks** (5 safety + 14 RLS + 10 schema + 9 bidirectional). |
| Production fail-closed config validation | **PASS** | Phases 7.3–7.3.2; strict `postgresql+psycopg` allowlist via `make_url()` with `from None` exception-chain suppression (zero credential leakage in messages or tracebacks), rejects weak/placeholder `SECRET_KEY`, `DEBUG=true`, wildcard CORS `*`, and weak encryption keys/key-ring entries in production; enforced in both `get_settings()` and `create_app()` before `build_engine()`. |
| PostgreSQL connection pool tuning & readiness `503` degradation | **PASS** | Phase 7.3; configurable `pool_size`/`max_overflow`/`pool_timeout`/`pool_recycle` + tested HTTP `503` on DB or Redis unavailability. |
| Bounded outbound webhook response & gzip-bomb guard | **PASS** | `Accept-Encoding: identity` + `iter_raw()` + 64 KiB cap before decompression. |
| SSRF pinned-IP + global IP (`100.64.0.0/10`) policy | **PASS** | Zero second DNS lookup, redirects/proxies disabled, strict host/port binding. |
| AES-256-GCM secret encryption + v1 migration + key-ring checks | **PASS** | `cryptography` AES-256-GCM `v2`, AAD org binding, full strength checks on active + previous keys. |
| Web security headers (`nosniff`, `DENY`, `no-referrer`) | **PASS** | Applied in `app/main.py` middleware and verified via integration test. |
| Deterministic EN/FA agent & safety gates | **PASS** | Phase 4.1.2 + Phase 7.2.3 execution-vs-quality separation (9 EN/FA cases, exit codes `0`–`5`). |
| Observability (`/health`, `/ready`, `/metrics`) | **PASS** | Bounded-cardinality `MetricsRegistry`; `/ready` returns `503` on dependency loss. |
| Redis AOF persistence & readiness probe in Compose | **PASS** (static) | Phase 7.3 updated `docker-compose.yml` (`--appendonly yes`, `/api/v1/ready`, `EVENT_BUS_BACKEND`); live container boot still `BLOCKED`. |
| Live PostgreSQL 16 + `pgvector` retrieval-to-answer integration | **PASS (CI; non-live chat wiring)** | Phases 7.4.4–7.6 run `test_phase744_postgres_retrieval_to_answer.py` in CI (`53173084797`) on `pgvector:pg16` under `app_runtime`: EN/FA hybrid retrieval, dedup, historical exclusion, cross-tenant isolation, `CitationService`, indirect injection quarantine (zero excerpt leakage + embedded chunk UUID cross-version blocking via `_collect_quarantine_identities()`), contradiction handoff, mandatory `EvidenceItemState.organization_id`, service conversation-org, explicit `AgentOutcome` allowlist, all-or-nothing atomic citation persistence, exact `verification_passed is True` attestation, semantic reason-code allowlisting, field-specific RFC 4122 UUIDv4 & `cit:<uuid4>:<uuid4>` contracts, cross-field identifier coherence, strict boolean metadata validation, and fail-closed quarantine/reference/evidence validators. Combined live PG16 + live Ollama/cloud LLM remains `BLOCKED`. |
| Live Ollama / cloud LLM semantic quality evaluation | **PARTIAL (fixture-based; qwen2.5 3/3, qwen3.5 1/3)** | Phase 7.4.3 fixed `langgraph_live_eval.py` status integrity (`partial` never yields `passed`) and repeated live Ollama `0.40.26` trials (`controlled_fixture`, NOT live PG 16 `pgvector`): `qwen2.5:7b-instruct` **3/3 `8/8`** (`9.3s` cold, `1.9–2.0s` warm) + OOD `shipping-sla` (`1.69s`, `cit-ship-5`, `verification_passed=True`); `qwen3.5:9b` **1/3 `8/8`** (2/3 failed closed with `provider_timeout` at ~30.1s; 1 passed at `27.5s`). Cloud providers & staging RAG eval remain `BLOCKED`. |
| Live Docker Compose multi-service runtime stack | **BLOCKED** | Static `docker compose config -q` passes in CI; `docker` CLI/daemon missing locally. |
| Local PostgreSQL 16 + `pgvector` runtime validation | **BLOCKED** | Local `C:\Program Files\PostgreSQL\19\bin` is major version `19` (incompatible with `phase7.2.5-pg16-v1` manifest & no authorized creds); PG 16 verified in CI only. |
| Live Redis 7 runtime validation (local) | **BLOCKED** | `127.0.0.1:6379` unreachable & no `redis-server`/`redis-cli` locally; verified in CI on `redis:7-alpine`. |
| Staging/production full DR drill (object storage, KMS, TLS, PITR) | **BLOCKED** | No staging/production environment, KMS, object storage, or reverse proxy CLI/credentials provisioned. |

## External Pre-Cutover Checklist (Must Execute Before Production)
1. Provision staging/production PostgreSQL 16 (+ `pgvector`, WAL archiving / PITR) and run `docs/OPERATIONS/webhook-worker-roles.sql`.
2. Provision Redis 7 with AOF persistence, TLS, authentication, and `EVENT_BUS_BACKEND=redis`.
3. Store `SECRET_KEY`, `WEBHOOK_ENCRYPTION_KEY`, and `WEBHOOK_ENCRYPTION_PREVIOUS_KEYS` in a dedicated KMS / secret manager (never `.env` in Git).
4. Configure versioned, encrypted backup of `DOCUMENT_STORAGE_PATH` object storage and rehearse full restore including KMS keys.
5. Configure TLS termination, rate limiting at ingress/WAF, log shipping, and alert rules for `/api/v1/ready` `503`, webhook terminal failures, and `retention_expired` events.
6. Run `python -m app.modules.agent.live_eval --provider <ollama|openai> --model <registered_model>` against the real target model and complete human review on normal-query cases.
7. Boot the full `docker-compose.yml` stack on a Docker-enabled staging host and verify build reproducibility, restart recovery, and least-privilege worker startup.
