"""Root router for API v1."""

from fastapi import APIRouter

from app.api.v1.health import router as health_router
from app.modules.agent.router import router as agent_router
from app.modules.analytics.router import router as analytics_router
from app.modules.audit.router import router as audit_router
from app.modules.auth.router import router as auth_router
from app.modules.auth.router import users_router
from app.modules.documents.router import router as documents_router
from app.modules.events.router import router as events_router
from app.modules.integrations.router import router as integrations_router
from app.modules.knowledge.router import router as knowledge_router
from app.modules.organizations.router import invitations_router
from app.modules.organizations.router import router as organizations_router
from app.modules.providers.router import admin_router as providers_admin_router
from app.modules.providers.router import org_router as providers_org_router
from app.modules.tickets.router import router as tickets_router

api_v1_router = APIRouter()
api_v1_router.include_router(health_router)
api_v1_router.include_router(auth_router)
api_v1_router.include_router(users_router)
api_v1_router.include_router(organizations_router)
api_v1_router.include_router(invitations_router)
api_v1_router.include_router(audit_router)
api_v1_router.include_router(documents_router)
api_v1_router.include_router(knowledge_router)
api_v1_router.include_router(providers_admin_router)
api_v1_router.include_router(providers_org_router)
api_v1_router.include_router(agent_router)
api_v1_router.include_router(tickets_router)
api_v1_router.include_router(analytics_router)
api_v1_router.include_router(integrations_router)
api_v1_router.include_router(events_router)
