# ADR-0004: Database Strategy and Alembic Migrations

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

Production deployments require PostgreSQL with `pgvector`, while local development and CI environments benefit from fast, zero-external-service automated testing.

## Decision

Use SQLAlchemy 2 and Alembic as the single schema source of truth targeting PostgreSQL + `pgvector`. Keep core models portable where practical so fast unit/integration tests can run on SQLite while PostgreSQL-specific vector/index features are isolated in dedicated migrations and adapters.

## Consequences

- Every schema change goes through a verified Alembic migration (`upgrade` and `downgrade`).
- Tests run reliably even when Docker/PostgreSQL is not installed locally.
