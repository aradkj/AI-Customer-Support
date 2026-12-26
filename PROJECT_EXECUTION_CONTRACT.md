\# AI Customer Support Platform — Independent Development Contract



\## 1. Project Mission



Build a professional, production-oriented AI Customer Support Platform that enables organizations across different industries to automate customer support using evidence-grounded AI, Retrieval-Augmented Generation (RAG), intelligent ticket management, and human-in-the-loop escalation.



This is a real software product, not a chatbot demonstration or a collection of disconnected AI features.



The system must prioritize correctness, traceability, security, reliability, and maintainability over superficial feature count.



\## 2. Product Requirements



The platform must support:



\- Multiple organizations and isolated knowledge bases.

\- Customer conversations and persistent conversation history.

\- Document upload, parsing, versioning, indexing, and lifecycle management.

\- Evidence-grounded responses with verifiable citations.

\- Hybrid local and cloud LLM providers.

\- Intelligent model routing.

\- Intent and risk classification.

\- LangGraph-based support workflows.

\- Evidence verification and uncertainty detection.

\- Automated ticket creation and lifecycle management.

\- Human handoff and operator workflows.

\- Configurable business integrations.

\- Admin and operator dashboards.

\- Evaluation, analytics, audit logging, and observability.



The core platform must remain industry-independent. Industry-specific behavior must be implemented through configuration, policies, and integration adapters rather than hardcoded business logic.



\## 3. Architectural Requirements



Use a Modular Monolith architecture.



Primary stack:



\- Python

\- FastAPI

\- LangGraph

\- PostgreSQL

\- pgvector

\- Redis where justified

\- SQLAlchemy

\- Alembic

\- React

\- TypeScript

\- Docker Compose

\- Pytest



AI infrastructure:



\- Local inference through Ollama.

\- Cloud LLM providers through independent adapters.

\- A unified provider interface.

\- Configurable model routing.

\- Provider health checks.

\- Timeout, retry, and error handling.

\- Usage and cost tracking.

\- Organization-level data transfer policies.



Do not couple business logic or LangGraph nodes directly to a specific LLM vendor.



Preserve a modular single-agent LangGraph workflow. Do not introduce unnecessary multi-agent orchestration.



\## 4. Mandatory Engineering Principles



1\. Implement complete, maintainable functionality.

2\. Use clear module boundaries and dependency inversion.

3\. Keep business logic separate from infrastructure.

4\. Use typed interfaces and explicit data contracts.

5\. Implement database migrations for schema changes.

6\. Maintain backward compatibility where applicable.

7\. Validate external input.

8\. Apply consistent error handling.

9\. Never hardcode secrets or credentials.

10\. Document architectural decisions.

11\. Avoid unnecessary dependencies.

12\. Avoid duplicated business logic.

13\. Never claim an operation succeeded without verifying its result.

14\. Never represent incomplete or mocked functionality as production-ready.



\## 5. RAG and Evidence Requirements



Implement a complete knowledge ingestion and retrieval pipeline.



Required capabilities:



\- Document parsing.

\- Structure-aware chunking.

\- Embedding generation.

\- Vector retrieval.

\- Hybrid lexical and semantic search.

\- Reranking.

\- Metadata filtering.

\- Document version management.

\- Citation generation.

\- Source validation.

\- Evidence sufficiency assessment.

\- Contradiction detection.

\- Retrieval evaluation.



Every generated factual answer must be traceable to supporting evidence.



The system must abstain or escalate when evidence is insufficient, contradictory, outdated, or inaccessible.



Citations must reference actual document versions and meaningful source locations.



\## 6. Agent Safety and Reliability



Implement explicit controls for:



\- Prompt injection.

\- Untrusted document content.

\- Unauthorized tool execution.

\- Sensitive customer information.

\- Organization isolation.

\- High-risk customer requests.

\- Unsupported factual claims.

\- Provider failures.

\- Tool execution failures.



Sensitive operations must require explicit authorization and, where appropriate, human approval.



Cloud fallback must never bypass organization-level data privacy policies.



The system must not invent citations, ticket IDs, customer records, payment results, or successful tool executions.



\## 7. Ticketing and Human Handoff



Implement a complete ticket lifecycle.



Required features:



\- Ticket creation.

\- Classification.

\- Priority assignment.

\- Operator assignment.

\- Status transitions.

\- Internal notes.

\- Conversation association.

\- Escalation reasons.

\- Operator review.

\- Audit history.



Human handoff must preserve conversation context, retrieved evidence, relevant decisions, and the reason for escalation.



\## 8. Security and Multi-Tenancy



Implement:



\- Authentication.

\- Role-based access control.

\- Organization-scoped authorization.

\- Database-level tenant filtering and isolation controls.

\- Secure document access.

\- Audit logging.

\- Secure secret handling.

\- API validation and rate limiting.

\- Appropriate data retention and deletion mechanisms.



Tenant isolation is a critical security requirement and must have dedicated automated tests.



\## 9. Development Roadmap



Follow these milestones in order:



Phase 0 — Architecture and Engineering Foundation



Phase 1 — Core Backend and Organization Management



Phase 2 — Document Management and RAG Engine



Phase 3 — Hybrid AI Provider Infrastructure



Phase 4 — Intelligent Support Agent



Phase 5 — Ticketing and Human Handoff



Phase 6 — Frontend and Business Integrations



Phase 7 — Evaluation, Security, and Production Readiness



Each milestone must be completed and independently validated before being considered finished.



Do not skip unfinished foundational requirements to accelerate later milestones.



\## 10. Continuous Execution Contract



Execution mode: CONTINUOUS



Scope: LARGE



Work autonomously across complete development milestones.



For each milestone:



1\. Inspect the existing implementation.

2\. Review dependencies and architectural constraints.

3\. Identify implementation gaps.

4\. Produce a concise technical plan.

5\. Implement the complete milestone.

6\. Write unit, integration, and regression tests.

7\. Run the relevant test suites.

8\. Perform security and code-quality reviews.

9\. Update documentation.

10\. Review the final changes.

11\. Commit and push the completed work.

12\. Verify the pushed commit and GitHub Actions CI.

13\. Produce a detailed engineering report.

14\. Continue to the next independent milestone when quality gates pass.



Do not stop after implementing a small feature.



Do not request approval for ordinary implementation decisions within the agreed architecture.



If a major architectural change becomes necessary, document the reason and its consequences before proceeding.



If a dependency is unavailable, implement and validate the independently testable portions, clearly document the limitation, and continue with other independent work.



Never fabricate test results, external service availability, CI status, or deployment success.



\## 11. Quality Gates



A milestone cannot be marked complete unless:



\- Required functionality is implemented.

\- Relevant automated tests pass.

\- Existing regressions are addressed.

\- Security requirements are validated.

\- Database migrations are verified when applicable.

\- Documentation is updated.

\- No unresolved critical security issue remains.

\- Git changes are committed and pushed.

\- The final commit SHA is recorded.

\- CI status is verified.



Skipped tests, environmental limitations, and known issues must be explicitly reported.



\## 12. Reporting Requirements



Produce a report for every completed milestone containing:



\- Milestone name.

\- Starting commit SHA.

\- Final commit SHA.

\- Implemented features.

\- Architectural changes.

\- Files and modules affected.

\- Database migrations.

\- New and updated tests.

\- Test execution results.

\- Coverage information.

\- Security review findings.

\- Known limitations.

\- Dependencies and external service requirements.

\- Commit and push verification.

\- GitHub Actions CI result.

\- Remaining work.

\- Recommended next milestone.



Maintain a cumulative development roadmap and update it after each milestone.



\## 13. Final Product Acceptance



The project is considered complete only when all eight development milestones have been implemented and validated.



The final product must provide a functional end-to-end customer support experience:



Customer message ? Intent and risk analysis ? Knowledge retrieval ? Evidence verification ? Grounded answer or human escalation ? Ticket lifecycle ? Operator resolution.



The hybrid provider system must be operational and configurable.



The application must be runnable using documented Docker Compose instructions.



The project must include reproducible evaluation datasets, security tests, integration tests, API documentation, and deployment documentation.



Do not declare the product production-ready merely because the application starts successfully.



\## Final Instruction



Treat this contract as the long-term engineering specification for the project.



Prioritize complete engineering outcomes, maintainable architecture, measurable AI reliability, and real operational functionality.



Work continuously across complete milestones, committing and pushing completed work and verifying CI after each milestone.



Do not replace missing functionality with demonstrations, placeholders, or unsupported claims of completion.

