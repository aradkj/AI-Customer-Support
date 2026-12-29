"""Liveness and readiness endpoints."""

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from app import __version__
from app.core.database import check_database_connectivity
from app.core.metrics import app_metrics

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
    bus = request.app.state.event_bus
    settings = request.app.state.settings
    if settings.event_bus_backend == "redis" and hasattr(bus, "ping"):
        bus_ok, bus_detail = bus.ping()
    else:
        bus_ok = True
        subs = bus.total_subscriber_count() if hasattr(bus, "total_subscriber_count") else 0
        bus_detail = f"in_memory (single-worker; subscribers={subs})"
    deps = {
        "database": DependencyStatus(status="ok" if db_ok else "unavailable", detail=db_detail),
        "event_bus": DependencyStatus(
            status="ok" if bus_ok else "unavailable",
            detail=bus_detail,
        ),
    }
    overall = "ok" if (db_ok and bus_ok) else "degraded"
    if not (db_ok and bus_ok):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status=overall,
        version=__version__,
        dependencies=deps,
    )


@router.get("/metrics", summary="Bounded-cardinality operational metrics snapshot")
async def metrics(request: Request) -> dict[str, object]:
    bus = request.app.state.event_bus
    subs = bus.total_subscriber_count() if hasattr(bus, "total_subscriber_count") else 0
    snap = app_metrics.snapshot(sse_active_subscribers=subs)
    snap["event_bus_backend"] = request.app.state.settings.event_bus_backend
    if hasattr(bus, "metrics_snapshot"):
        snap["event_bus"] = bus.metrics_snapshot()
    return snap
