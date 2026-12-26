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
