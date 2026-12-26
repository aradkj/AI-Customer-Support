"""Modular monolith bounded contexts.

Each module keeps domain logic, application services, and infrastructure adapters separate:
- organizations: tenants, memberships, RBAC, data-transfer policies (Phase 1)
- auth: authentication, sessions/JWT, authorization helpers (Phase 1)
- knowledge: documents, versions, chunking, embeddings, RAG engine (Phase 2)
- providers: unified LLM provider interface, Ollama, cloud adapters, routing (Phase 3)
- agent: LangGraph single-agent workflow, intent/risk, evidence verification (Phase 4)
- tickets: ticket lifecycle, escalation, handoff, operator workflows (Phase 5)
- integrations: configurable business integration adapters (Phase 6)
- audit: cross-cutting audit event recording (Phase 1+)
- evaluation: retrieval and answer quality evaluation harness (Phase 7)
"""
