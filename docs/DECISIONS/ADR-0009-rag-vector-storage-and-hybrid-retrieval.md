# ADR-0009: Vector Storage, Hybrid Retrieval, and Embedding Space Isolation

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

The RAG foundation must support PostgreSQL with `pgvector`, multilingual lexical search, future embedding model upgrades without mixing incompatible vector spaces, and fast portable unit/integration testing.

## Decision

1. **Multi-Model Vector Schema**: Store explicit `(embedding_provider, embedding_model, embedding_dimensions)` on every `chunk_embeddings` row alongside `embedding_json` (portable) and a PostgreSQL native `embedding_vec vector` column (unfixed dimension, populated on PostgreSQL and queried via cosine distance `<=>`). Retrieval always filters by exact provider, model, and dimensions before similarity scoring.
2. **Multilingual Lexical Search**: Use PostgreSQL `GIN (to_tsvector('simple', content))` with `plainto_tsquery('simple', :q)` and `ts_rank` to avoid English-only stemming assumptions. Use Unicode token-overlap fallback on SQLite.
3. **Hybrid Fusion**: Combine semantic and lexical candidate rankings using **Reciprocal Rank Fusion (RRF)** (`1 / (k + rank)`, default `k=60`), followed by exact `content_checksum` deduplication and deterministic `BaselineOverlapReranker` keeping retrieval and rerank scores separate.
4. **No Fake Live Embeddings**: `OllamaEmbeddingProvider` calls `POST /api/embed` and validates dimensions/finiteness; when no embedding model is configured, `UnconfiguredEmbeddingProvider` fails explicitly. `DeterministicTestEmbeddingProvider` is strictly for tests and CI evaluation.
5. **ANN Index Deferred**: Exact `<=>` scan over tenant- and model-filtered subsets is fast and exact for initial scale; HNSW indexes can be added in a dedicated migration once a fixed production embedding model/dimension is selected.

## Consequences

- Incompatible embedding spaces can never be compared.
- PostgreSQL CI validates real `pgvector` persistence, `<=>` distance, `'simple'` FTS, and `FORCE ROW LEVEL SECURITY` on all 7 Phase 2 tables under the non-superuser `app_runtime` role.
