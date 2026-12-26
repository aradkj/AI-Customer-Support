# ADR-0001: Modular Monolith Architecture

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

The platform must support multi-tenant organizations, RAG ingestion/retrieval, hybrid AI routing, a LangGraph agent workflow, ticketing, and human handoff with strong consistency, security, and maintainability.

## Decision

Adopt a **Modular Monolith** under `backend/app/modules/` with clear bounded contexts, typed contracts, and dependency inversion. Keep cross-cutting infrastructure in `backend/app/core/`.

## Consequences

- Single deployable backend simplifies transactions, tenant isolation enforcement, and local/CI testing.
- Modules can be extracted into separate services later if scale demands it.
- Module boundaries must be enforced by code review and tests.
