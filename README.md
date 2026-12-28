# AI Customer Support Platform

A production-oriented, multi-tenant AI Customer Support Platform built as a **Modular Monolith** with evidence-grounded RAG, hybrid local/cloud LLM routing, LangGraph single-agent workflows, automated ticketing, and human-in-the-loop escalation.

## Architecture Overview

- **Backend**: Python, FastAPI, SQLAlchemy 2, Alembic, Pydantic Settings, LangGraph
- **Database**: PostgreSQL + `pgvector` (SQLite supported for fast local tests and development)
- **Cache/Queue (where justified)**: Redis
- **Frontend**: React, TypeScript, Vite
- **AI Providers**: Local inference via Ollama + independent cloud provider adapters behind a unified interface
- **Containerization**: Docker Compose

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/DECISIONS/](docs/DECISIONS/) for design details and ADRs.

## Repository Structure

```text
backend/        FastAPI modular monolith, Alembic migrations, Pytest suite, Dockerfile
frontend/       React + TypeScript dashboard shell, Dockerfile
docs/           Architecture docs, ADRs, cumulative roadmap, milestone reports
.github/        GitHub Actions CI workflow
docker-compose.yml
.env.example
```

## Local Development

### Backend

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -e "backend[dev]"

cd backend
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

Endpoints:
- `GET /api/v1/health` — liveness probe
- `GET /api/v1/ready` — readiness probe (checks database connectivity)
- `GET /api/v1/docs` — OpenAPI / Swagger UI (includes Auth, Users, Organizations, Memberships, Invitations, Data-Transfer Policies, and Audit Events)

### Phase 1 API Overview
- **Auth**: `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`
- **Current User**: `GET /api/v1/users/me`, `PATCH /api/v1/users/me`, `POST /api/v1/users/me/password`, `GET /api/v1/users/me/memberships`
- **Organizations**: `POST/GET /api/v1/organizations`, `GET/PATCH /api/v1/organizations/{org_id}`, `POST .../deactivate`, `POST .../reactivate`
- **Data-Transfer Policy**: `PUT /api/v1/organizations/{org_id}/policy`, `POST /api/v1/organizations/{org_id}/policy/evaluate`
- **Memberships**: `GET /api/v1/organizations/{org_id}/members`, `GET .../members/{id}`, `PATCH .../role`, `POST .../suspend`, `POST .../revoke`, `POST .../transfer-ownership`
- **Invitations**: `POST/GET /api/v1/organizations/{org_id}/invitations`, `POST .../revoke`, `POST /api/v1/invitations/accept`
- **Audit**: `GET /api/v1/organizations/{org_id}/audit-events`

### Phase 2 API Overview (Documents, Knowledge Base & RAG)
- **Collections**: `POST/GET /api/v1/organizations/{org_id}/collections`, `GET/PATCH .../collections/{collection_id}`, `POST .../archive`, `POST/GET/DELETE .../documents`
- **Documents & Versioning**: `POST/GET /api/v1/organizations/{org_id}/documents`, `GET/PATCH/DELETE .../documents/{document_id}`, `POST/GET .../versions`, `POST .../archive`, `GET .../jobs`, `POST .../jobs/{job_id}/retry`
- **Hybrid Retrieval & Citations**: `POST /api/v1/organizations/{org_id}/retrieval/query`, `GET /api/v1/organizations/{org_id}/citations/{citation_id}`

Supported upload formats: `.pdf`, `.docx`, `.html`/`.htm`, `.md`, `.txt` (validated by size, extension, filename normalization, and magic-byte/binary checks).
Live embeddings use `EMBEDDING_PROVIDER=ollama` with a dedicated embedding model (e.g., `ollama pull nomic-embed-text`).

### Phase 3 API Overview (Hybrid AI Providers, Routing & Usage)
- **Platform Admin (platform_admin only)**: `GET /api/v1/admin/providers`, `POST .../providers/{id}/health`, `GET .../providers/models`, `POST .../providers/{id}/discover`
- **Org AI Config & Routing**: `GET/PUT /api/v1/organizations/{org_id}/ai/config`, `POST .../ai/route-preview`
- **Usage & Reindexing**: `GET /api/v1/organizations/{org_id}/ai/usage`, `GET .../ai/embedding-status`, `POST .../ai/reindex`, `GET .../ai/reindex-jobs`

### Phase 4 API Overview (Intelligent Support Agent)
- **Conversations & Messages**: `POST/GET /api/v1/organizations/{org_id}/conversations`, `GET .../{conversation_id}`, `GET/POST .../{conversation_id}/messages`
- **Agent Execution Trace**: `GET /api/v1/organizations/{org_id}/conversations/{conversation_id}/executions`

Single-agent **LangGraph** workflow with multilingual (EN/FA) intent/language/risk classification, prompt-injection defense, organization-scoped Phase 2 RAG retrieval, evidence sufficiency/contradiction/staleness verification, privacy-enforced Phase 3 provider routing, citation & action-claim verification, safe abstention/clarification, and human-handoff recommendation.

### Phase 5 API Overview (Ticketing & Human Handoff)
- **Customer**: `GET /api/v1/organizations/{org_id}/tickets/my`, `POST .../tickets`, `GET .../{id}`, `GET/POST .../{id}/messages`, `POST .../{id}/reopen`
- **Operator**: `GET .../tickets` (filters/pagination/search), `GET .../{id}/history`, `POST .../{id}/assign`, `POST .../{id}/unassign`, `POST .../{id}/status`, `PATCH .../{id}/priority`, `PATCH .../{id}/category`, `POST .../{id}/escalate`, `POST .../{id}/internal-notes`, `POST .../{id}/reply`, `POST .../{id}/resolve`, `POST .../{id}/close`

### Phase 6 Platform Overview (Frontend, Analytics, Integrations & SSE)
- **Frontend**: Responsive React + strict TypeScript workspace with EN (LTR) / FA (RTL), in-memory access token, org-switch state isolation, Support Chat, Customer Ticket Portal, Operator Inbox, Supervisor/Admin Dashboard, Knowledge Base, AI Config, Integrations, and Organizations.
- **Analytics**: `GET /api/v1/organizations/{org_id}/analytics/overview`
- **Integrations & Webhooks**: `GET/POST /api/v1/organizations/{org_id}/integrations`, `GET/PATCH/DELETE .../{id}`, `POST .../health`, `GET .../deliveries`, `POST .../test-event`, `POST .../inbound` (HMAC-SHA256 + timestamp + replay nonce)
- **Realtime SSE**: `GET /api/v1/organizations/{org_id}/events/stream`

### Frontend

```bash
cd frontend
npm install
npm run dev
```

### Docker Compose

```bash
cp .env.example .env
# Edit .env and set a strong SECRET_KEY before non-local use
docker compose up --build
```

To include the optional local Ollama container:

```bash
docker compose --profile local-ai up --build
```

## Quality Checks

```bash
# Backend
cd backend
ruff check app tests
ruff format --check app tests
pytest --cov=app --cov-report=term-missing

# Frontend
cd frontend
npm run typecheck
npm run build
```

## Roadmap

Track milestone progress in [docs/ROADMAP.md](docs/ROADMAP.md).
