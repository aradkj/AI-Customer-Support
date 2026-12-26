# ADR-0003: Single-Agent LangGraph Workflow

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

The support flow requires deterministic intent/risk analysis, knowledge retrieval, evidence verification, abstention/escalation, and ticket creation.

## Decision

Use a single modular LangGraph workflow rather than multi-agent orchestration.

## Consequences

- Easier to trace, evaluate, test, and audit every decision step.
- Lower latency and fewer failure modes than cooperating autonomous agents.
