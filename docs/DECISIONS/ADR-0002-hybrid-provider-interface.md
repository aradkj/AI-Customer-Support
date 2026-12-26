# ADR-0002: Unified Hybrid LLM Provider Interface

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

Organizations have varying privacy, cost, latency, and reliability requirements. Some prohibit sending customer data to external cloud APIs.

## Decision

Define a vendor-neutral LLM provider interface in `app/modules/providers/` with independent adapters for Ollama (local) and cloud providers. Enforce organization-level `DataTransferPolicy` in the router before any cloud fallback is allowed.

## Consequences

- Business logic and LangGraph nodes stay decoupled from vendor SDKs.
- Cloud fallback can never bypass tenant privacy policies.
