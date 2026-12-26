# Cumulative Development Roadmap

| Phase | Milestone | Status | Commit SHA | Notes |
| --- | --- | --- | --- | --- |
| Phase 0 | Architecture and Engineering Foundation | Closed (CI Passed) | `a09f7f8` | Pushed to GitHub (`main`). CI run `51953068646` passed (Backend lint/migrations/tests, Frontend typecheck/build, Docker Compose validate). |
| Phase 1 | Core Backend and Organization Management | Closed (CI Passed) | `11e0f6c` | Auth (scrypt/JWT/rotating refresh+replay), RBAC, orgs, memberships, ownership transfer, hashed invitations, data-transfer policies, audit logging, PostgreSQL `FORCE RLS` verified on `pgvector:pg16` non-superuser role. CI run `51955405737` passed (4/4 jobs, 93% cov). |
| Phase 1.1 | Atomic Refresh Token Rotation Hardening | Closed (CI Passed) | `ae9a3db` | Conditional atomic UPDATE (`revoked_at IS NULL AND expires_at > now`), concurrent replay family revocation, synchronized PostgreSQL concurrency tests. CI run `51956720074` passed (4/4 jobs, 93% cov). |
| Phase 2 | Document Management and RAG Engine | Closed (CI Passed) | `9c060fd` | Collections, secure local storage, PDF/DOCX/HTML/MD/TXT parsers, immutable versioning, structure-aware chunking, Ollama embedding adapter, `pgvector` + multilingual `'simple'` FTS hybrid RRF retrieval, citations, sufficiency/conflict diagnostics, evaluation harness, `FORCE RLS` on 7 new tables verified on `pgvector:pg16` non-superuser role. CI run `51958703886` passed (4/4 jobs, 88% cov). |
| Phase 3 | Hybrid AI Provider Infrastructure | Closed (CI Passed) | `a57da8d` | Unified provider contracts, Ollama & OpenAI-compatible adapters, thread-safe registry + cached health, privacy-enforced router (`LOCAL_ONLY`/fail-closed `HYBRID`), bounded retries, usage ledger, non-destructive embedding reindexing, `FORCE RLS` on 3 new tables verified on `pgvector:pg16` non-superuser role. CI run `51966653195` passed (4/4 jobs, 86% cov). |
| Phase 4 | Intelligent Support Agent | Next | — | LangGraph single-agent workflow, intent/risk, prompt-injection defense, evidence verification |
| Phase 5 | Ticketing and Human Handoff | Pending | — | Ticket lifecycle, escalation reasons, operator workflows, context preservation, audit trail |
| Phase 6 | Frontend and Business Integrations | Pending | — | Admin/operator dashboards, chat UI, integration adapters |
| Phase 7 | Evaluation, Security, and Production Readiness | Pending | — | Reproducible eval datasets, security tests, deployment docs, full acceptance check |
