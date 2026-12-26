# ADR-0011: Hybrid AI Provider System, Intelligent Routing & Privacy Enforcement

- **Status**: Accepted
- **Date**: 2026-12-26

## Context

The platform must support local inference (Ollama) and external cloud LLM providers (OpenAI-compatible) behind a unified interface while guaranteeing that fallback, retries, and misconfiguration can never bypass organization data-transfer policies.

## Decision

1. **Unified Capability Contracts (`app/ai/contracts.py`)**: Separate `AIProvider`, `ChatProvider`, and `EmbeddingCapableProvider` protocols with typed DTOs and normalized `ProviderErrorKind`. Reuse Phase 2 `EmbeddingProvider` inside `OllamaProvider` instead of duplicating embedding logic.
2. **SSRF-Safe Base URLs**: Validate provider URLs with `validate_provider_base_url`. Only local Ollama explicitly permits `localhost`/private hosts; cloud base URLs reject loopback, private, link-local, reserved, multicast, unspecified, IPv4-mapped IPv6, and embedded-credential URLs, and support optional preflight DNS resolution (`resolve_dns=True`) plus explicit `allowed_hostnames` allowlists. *(Residual limitation: preflight DNS resolution reduces internal-IP SSRF exposure but does not by itself eliminate DNS-rebinding/TOCTOU risks at connect time without IP pinning.)*
3. **Privacy-Enforced Routing (`app/modules/providers/router_service.py`)**: Evaluate **every** primary and fallback candidate through `DataTransferPolicyEvaluator` + `DataClassification` (`public`, `internal`, `confidential`, `restricted`). Re-verify cloud transfer eligibility right before every dispatch. Missing/uncertain classification fails closed under `HYBRID_WITH_DATA_RESTRICTIONS`.
4. **Bounded Retry & Honest Usage**: Retry only transient errors (`timeout`, `rate_limit`, `unavailable`) with exponential backoff + jitter. Record `AIUsageEvent` with nullable token/cost fields (never inventing unknown counts or costs).
5. **Non-Destructive Embedding Reindexing**: `EmbeddingReindexService` defaults `classification` to `None` (never silently upgrading unclassified content to `INTERNAL`), enforces registry registration/enabled/configured/capability state plus organization `allowed_providers_json` and `allowed_models_json`, validates returned vector count/dimensions/finiteness per batch, commits the job row before batching so rollbacks never lose failure history, and emits audit events for denials, requests, success, and failure.

## Consequences

- `LOCAL_ONLY` organizations can never transmit prompts, documents, or embeddings to cloud providers even if misconfigured with cloud preferences and fallback enabled.
- Platform-level credentials remain strictly in environment variables, inaccessible to organization admins.
