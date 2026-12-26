# Architecture Baseline

## Style: Modular Monolith

The platform uses a **Modular Monolith** to preserve strong domain boundaries, transactional consistency, and operational simplicity while remaining industry-independent.

Each bounded context lives under `backend/app/modules/<module>/`:

| Module | Responsibility | Target Phase |
| --- | --- | --- |
| `organizations` | Tenants, memberships, RBAC, data-transfer policies | Phase 1 |
| `auth` | Authentication, token/session handling, authorization guards | Phase 1 |
| `audit` | Append-only audit event recording across sensitive operations | Phase 1+ |
| `knowledge` | Documents, versions, parsing, chunking, embeddings, hybrid RAG | Phase 2 |
| `providers` | Unified LLM provider interface, Ollama, cloud adapters, routing, usage tracking | Phase 3 |
| `agent` | Single-agent LangGraph workflow, intent/risk classification, evidence verification | Phase 4 |
| `tickets` | Ticket lifecycle, escalation, operator notes, human handoff | Phase 5 |
| `integrations` | Configurable business integration adapters | Phase 6 |
| `evaluation` | Reproducible retrieval and answer quality evaluation harness | Phase 7 |

## Cross-Cutting Core (`backend/app/core/`)

- `config.py`: Typed environment-driven `Settings` with production safety validation.
- `logging.py`: Structured JSON / text logging with `request_id` correlation via `ContextVar`.
- `errors.py`: Domain exception hierarchy mapped to standardized JSON error payloads.
- `database.py`: SQLAlchemy 2 engine/session factory and connectivity probe (PostgreSQL + pgvector in deployment, SQLite for fast isolated tests).
- `types.py`: Shared typed IDs (`OrganizationId`, `UserId`, etc.) and enums (`UserRole`, `DataTransferPolicy`).

## Key Architectural Guarantees

1. **No Vendor Coupling**: Business logic and LangGraph nodes depend only on abstract provider contracts, never a specific LLM SDK.
2. **Single-Agent Workflow**: A modular LangGraph state machine with deterministic routing and guardrails—no unnecessary multi-agent orchestration.
3. **Tenant Isolation First**: Every tenant-owned entity carries `organization_id`, enforced in application authorization and database queries with dedicated security tests.
4. **Policy-Gated Cloud Fallback**: Organization-level `DataTransferPolicy` governs whether data may leave local inference boundaries.
5. **Industry Independence**: Domain-specific policies and external systems live in configuration and integration adapters.
