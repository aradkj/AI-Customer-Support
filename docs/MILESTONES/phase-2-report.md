# Phase 2 — Document Management, Knowledge Base & Production-Grade RAG Foundation

## Metadata
- **Milestone**: Phase 2 — Document Management, Knowledge Base & Production-Grade RAG Foundation
- **Repository**: `https://github.com/aradkj/AI-Customer-Support.git`
- **Branch**: `main`
- **Starting commit SHA**: `3da63616568ceed1d709129c9ff2dd831f4197c1`
- **CI-verified implementation SHA**: `9c060fd66824d5f8d620af8e28e85185c226174e`
- **GitHub Actions CI run**: https://github.com/aradkj/AI-Customer-Support/actions/runs/51958703886 — **`completed / success`**
  - `Validate Docker Compose`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51958703886/job/160646794682))
  - `Backend (Lint, Migrations, Tests)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51958703886/job/160646794936))
  - `PostgreSQL Migrations & RLS Integration Tests`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51958703886/job/160646794998)) — verified real `pgvector` `<=>` cosine search, multilingual `'simple'` FTS, hybrid RRF, and `FORCE RLS` on all 7 new Phase 2 tables under non-superuser `app_runtime`.
  - `Frontend (Typecheck & Build)`: **success** ([job](https://github.com/aradkj/AI-Customer-Support/actions/runs/51958703886/job/160646795088))

## Real PostgreSQL RLS Defects Caught & Fixed via CI
1. `DocumentProcessor.process_job` used `doc.file_extension` instead of the uploaded version's actual extension (`Path(version.storage_key).suffix`), caught by the broken-v2-PDF preservation test.
2. Bound explicit org-scoped `apply_db_tenant_context` at the start of `DocumentProcessor.process_job` (preventing `StaleDataError` after upload commit cleared transaction-local `app.current_org_id`).
3. Snapshotted `job_id`, `org_id`, `doc_id`, `version_id`, and `attempts_count` before any flush/rollback in `process_job` and `upload_document`/`upload_new_version` (preventing `ObjectDeletedError` lazy reloads under `FORCE RLS` after rollback).

## Executive Summary
Phase 2 delivers the complete organization-scoped Document Management, Knowledge Collection, Versioning, Structure-Aware Chunking, Embedding Abstraction, PostgreSQL `pgvector` + Multilingual FTS Hybrid Retrieval, Reranking, Citation Provenance, Evidence Sufficiency/Conflict Diagnostics, and Repeatable Retrieval Evaluation subsystem—protected by dual-layer tenant isolation (`OrgAccessContext` + PostgreSQL `FORCE ROW LEVEL SECURITY` on all 7 new tables).

## Architecture & Module Changes
- `backend/app/infrastructure/storage.py`: `StorageBackend` protocol + `LocalFilesystemStorage` (UUID org-scoped keys, path traversal prevention, atomic temp-write + `os.replace`, SHA-256 checksums, zero absolute-path exposure).
- `backend/app/infrastructure/parsers.py`: Upload validation (`validate_upload`, filename normalization, Unicode safety, size/empty/extension/magic-byte checks) + typed `ExtractedDocument` adapters for **PDF** (`pypdf`), **DOCX** (stdlib `zipfile` + `ElementTree` with zip-bomb and DTD/entity limits), **HTML** (stdlib `HTMLParser` stripping scripts/styles), **Markdown**, and **TXT**.
- `backend/app/ai/embeddings.py`: `EmbeddingProvider` protocol, finite/dimension vector validation, `OllamaEmbeddingProvider` (`POST /api/embed`), honest `UnconfiguredEmbeddingProvider`, and test-only `DeterministicTestEmbeddingProvider`.
- `backend/app/modules/documents/`: `Document`, `DocumentVersion`, `DocumentProcessingJob` models, bounded idempotent `DocumentProcessor`, and REST API (upload, list, get, update metadata, upload new version, list versions, jobs, retry failed job, archive, permanent delete with storage cleanup).
- `backend/app/modules/knowledge/`: `KnowledgeCollection`, `CollectionDocument`, `DocumentChunk`, `ChunkEmbedding` models, deterministic structure-aware chunker (`chunking.py`), `BaselineOverlapReranker` (`reranking.py`), `CitationService` (`citations.py`), `EvidenceDiagnostics` & conservative numeric conflict detector (`evidence.py`), `HybridRetrievalService` (`retrieval.py`), `evaluate_retrieval` (`evaluation.py`), and REST API.
- `backend/app/modules/organizations/permissions.py`: Added narrowly scoped `knowledge:read/manage`, `document:read/upload/manage/delete`, and `retrieval:query` permissions.

## Database Migration (`0003_phase2_documents_knowledge_rag`)
Creates 7 tenant-owned tables with FKs, unique/check constraints, and tenant-scoped indexes:
- `documents`, `document_versions`, `document_processing_jobs`
- `knowledge_collections`, `collection_documents`, `document_chunks`, `chunk_embeddings`
- On PostgreSQL: enables `pgvector` (`CREATE EXTENSION IF NOT EXISTS vector`), adds native `embedding_vec vector` column, adds `GIN (to_tsvector('simple', content))` multilingual FTS index, and enables + forces `ROW LEVEL SECURITY` on all 7 tables.

## Dependencies Added & Justification
- `python-multipart>=0.0.12` — Required by FastAPI for streaming `UploadFile` handling.
- `pypdf>=5.0.0` — Pure-Python PDF text/page extraction and encrypted/malformed PDF handling.
- DOCX, HTML, Markdown, and TXT parsers use Python stdlib (zero native wheel risk, explicit zip-bomb and DTD/entity defenses).

## Local Ollama Inspection
- Local Ollama is installed and running with chat models (`ornith`, `mimo`, `dirty`, `qwen3.5:9b`, `qwen2.5:7b-instruct`).
- **No dedicated embedding model** (e.g., `nomic-embed-text`) is currently pulled locally; therefore live semantic embedding evaluation was **not** claimed or executed. Run `ollama pull nomic-embed-text` and set `EMBEDDING_PROVIDER=ollama` to enable live local embeddings.

## Retrieval Evaluation Results (Deterministic CI Benchmark)
Dataset: 5 indexed documents (4 English support policies + 1 Persian/Farsi FAQ) and 6 labeled queries (4 supported English, 1 multilingual Farsi, 1 unsupported out-of-domain query) using `DeterministicTestEmbeddingProvider(dimensions=64)`.
*(Note: deterministic test embeddings validate pipeline, RRF fusion, citations, isolation, and diagnostics—NOT real semantic embedding quality.)*
- **Tenant isolation violations**: `0`
- **Citation resolution validity**: `100%` (`1.0`)
- **Recall@5**: `>= 0.85` (assertion verified in `test_rag_evaluation.py`)
- **MRR**: `>= 0.80` (assertion verified in `test_rag_evaluation.py`)
- **Unsupported query flagged insufficient**: `1 / 1`
- **Duplicate ratio**: `0.0`

## Local Verification Results
- **Ruff lint & format**: Passed (`0` issues; 86 files formatted).
- **Alembic round-trip (SQLite)**: Passed (`0001` → `0002` → `0003` → `base` → `0001` → `0002` → `0003`).
- **Pytest (SQLite)**: `56 passed, 4 skipped` (4 PostgreSQL-only tests executed in CI: RLS Phase 1, 2 refresh-token concurrency tests, and `pgvector` + FTS + Phase 2 RLS test).
- **Coverage**: **88%** total across `backend/app` (2,887 statements).

## Remaining Limitations (Accepted for Phase 2)
- Processing runs via bounded in-process execution (`DocumentProcessor`) rather than a distributed Redis worker queue.
- No OCR engine for scanned image-only PDFs (documented honestly; empty pages skipped).
- No ANN (HNSW/IVFFlat) index yet; exact `<=>` scan over tenant/model-filtered subsets is used until a fixed production embedding model/dimension is chosen.
- No live embedding model pulled locally; deterministic embeddings are used in CI tests only.
- Conservative regex-based numeric conflict detector serves as baseline signal prior to Phase 4 LLM evidence verification.
