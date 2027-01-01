# Phase 7.5.8 — Field-Specific Identifier Contracts, Canonical Citation Validation & Persistence Integrity Closure

- **Starting HEAD:** `d062f5984b0c8ffaeacc481c1b287cc8cbeddce8`
- **Implementation Commit:** `90845d3dd3037a72c2a501430113787ed68a3013` (`main`)
- **Verified CI Run (implementation):** [`53168114325`](https://github.com/aradkj/AI-Customer-Support/actions/runs/53168114325) — `completed / success` (**5/5 jobs passed**, `attempt=1`)
- **Architecture:** Modular Monolith + single-agent LangGraph workflow (unchanged; zero multi-agent orchestration)

---

## 1. Authoritative Production Identifier Contracts

Verified across all model definitions (`git grep "default=lambda: str(uuid"`): every primary key in the repository uses `str(uuid.uuid4())`, and `build_citation_id()` in `backend/app/modules/knowledge/citations.py` produces `cit:<version_id>:<chunk_id>`.

| Field | Authoritative Contract | Validator (`service.py`) |
| --- | --- | --- |
| `quarantined_chunks.chunk_id` | Canonical lowercase RFC 4122 UUIDv4 (36 chars) | `_safe_uuid_id()` |
| `quarantined_chunks.document_id` | Canonical lowercase RFC 4122 UUIDv4 (36 chars) | `_safe_uuid_id()` |
| `quarantined_chunks.citation_id` | `cit:<uuid4_version_id>:<uuid4_chunk_id>` | `_safe_citation_id()` |
| `claim_verification_results.citation_ids[]` | `cit:<uuid4_version_id>:<uuid4_chunk_id>` | `_safe_citation_id()` |
| `conflicts.chunk_ids[]` | Canonical lowercase RFC 4122 UUIDv4 (36 chars) | `_safe_uuid_id()` |

Removed the permissive generic `_safe_id()`, `_UUID_RE`, `_CITATION_ID_RE`, and `_SHORT_ID_RE`.

---

## 2. Validator Details

- **`_safe_uuid_id(raw)`:** Requires `isinstance(raw, str) and len(raw) == 36`, parses via `uuid.UUID(raw)`, enforces `parsed.version == 4`, `parsed.variant == uuid.RFC_4122`, and exact canonical lowercase match `str(parsed) == raw` (rejects uppercase hex, whitespace padding, UUIDv1, non-RFC 4122 variant, missing hyphens, and any short/free-text string).
- **`_safe_citation_id(raw)`:** Requires exact 3-part `:` split (`parts[0] == "cit"`) with both `parts[1]` and `parts[2]` passing `_safe_uuid_id()`.
- **Reason-code compatibility:** Phase 7.5.7 `_KNOWN_REASON_CODES` and `_KNOWN_REASON_PREFIXES` allowlists remain completely intact (`uncovered_factual_unit:redacted`, `fabricated_citation:redacted`, etc.).

---

## 3. Regression Tests & Verification

- Added `backend/tests/security/test_phase758_field_specific_identifier_integrity.py` covering non-canonical/non-v4 UUIDs (uppercase hex, whitespace, v1, non-RFC4122 variant, missing hyphens, short/free-text/underscore strings), non-canonical citation IDs, and end-to-end `SupportAgentService` persistence proving field-specific separation (`UUID` rejected in `citation_id`, `cit:<uuid>:<uuid>` rejected in `chunk_ids`).
- Updated synthetic short-text fixture IDs in `test_phase756_diagnostic_and_boolean_integrity.py` and `test_phase757_reason_code_privacy_integrity.py` to match the strict production UUIDv4 / `cit:<uuid4>:<uuid4>` contract.
- Local verification:
  - `ruff check` & `ruff format --check`: passed cleanly across all 4 files (`All checks passed!`, `4 files already formatted`).
  - Phase 7.5.6 + 7.5.7 + 7.5.8 re-run: **39/39 passed**.
  - Full Phase 4.1–7.5.8 run (prior to updating the 2 synthetic fixture IDs + uppercase hex test): **224 passed, 4 expected-stricter/fixture updates, 2 skipped** (`test_phase744_postgres_retrieval_to_answer.py` skipped locally on SQLite; ran live and passed in CI `53168114325`).

---

## 4. CI Verification (`53168114325`)

All 5 required jobs completed successfully on `90845d3dd3037a72c2a501430113787ed68a3013`:

| Job | Status | Conclusion | Completed (UTC) |
| --- | --- | --- | --- |
| `Validate Docker Compose` | `completed` | `success` | `2027-01-01T16:45:53Z` |
| `Browser E2E (Playwright)` | `completed` | `success` | `2027-01-01T16:46:44Z` |
| `Backend (Lint, Migrations, Tests)` | `completed` | `success` | `2027-01-01T16:47:16Z` |
| `Frontend (Typecheck & Build)` | `completed` | `success` | `2027-01-01T16:46:05Z` |
| `PostgreSQL Migrations & RLS Integration Tests` | `completed` | `success` | `2027-01-01T16:49:43Z` |

---

## 5. Remaining External Limitations

- **CI PostgreSQL 16 integration:** PASS (`53168114325`, non-live chat wiring).
- **Controlled-fixture live Ollama evaluation:** Verified in Phase 7.4.3 (`qwen2.5:7b-instruct` 3/3 `8/8` + OOD; `qwen3.5:9b` 1/3 under 30s timeout).
- **Combined live PG16 `pgvector` + live Ollama/cloud LLM, local Docker/Redis 7 runtime, cloud LLM eval, and staging/production DR:** `BLOCKED`.
