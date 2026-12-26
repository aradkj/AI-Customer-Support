"""Liveness and readiness endpoints."""

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from app import __version__
from app.core.database import check_database_connectivity

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    version: str
    environment: str


class DependencyStatus(BaseModel):
    status: str
    detail: str


class ReadinessResponse(BaseModel):
    status: str
    version: str
    dependencies: dict[str, DependencyStatus]


@router.get("/health", response_model=HealthResponse, summary="Liveness probe")
async def health(request: Request) -> HealthResponse:
    settings = request.app.state.settings
    return HealthResponse(
        status="ok",
        version=__version__,
        environment=settings.app_env,
    )


@router.get("/ready", response_model=ReadinessResponse, summary="Readiness probe")
async def ready(request: Request, response: Response) -> ReadinessResponse:
    db_ok, db_detail = check_database_connectivity(request.app.state.engine)
    deps = {
        "database": DependencyStatus(status="ok" if db_ok else "unavailable", detail=db_detail),
    }
    overall = "ok" if db_ok else "degraded"
    if not db_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status=overall,
        version=__version__,
        dependencies=deps,
    )
