"""FastAPI application factory and entrypoint."""

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.ai.adapters.ollama import OllamaProvider
from app.ai.adapters.openai_compatible import OpenAICompatibleProvider
from app.ai.contracts import ModelDescriptor
from app.ai.embeddings import (
    EmbeddingProvider,
    OllamaEmbeddingProvider,
    UnconfiguredEmbeddingProvider,
)
from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.database import build_engine, build_session_factory
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx
from app.core.metrics import app_metrics
from app.core.rate_limit import InMemoryRateLimiter
from app.core.types import AICapability, ProviderLocality
from app.infrastructure.storage import LocalFilesystemStorage, StorageBackend
from app.modules.events.bus import EventBus
from app.modules.events.factory import build_event_bus
from app.modules.providers.registry import ProviderRegistry

logger = logging.getLogger(__name__)


def _build_default_embedder(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_provider == "ollama":
        return OllamaEmbeddingProvider(
            base_url=settings.ollama_base_url,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )
    return UnconfiguredEmbeddingProvider(
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
    )


def _build_default_registry(settings: Settings) -> ProviderRegistry:
    registry = ProviderRegistry(health_ttl_seconds=settings.provider_health_ttl_seconds)
    ollama = OllamaProvider(
        base_url=settings.ollama_base_url,
        default_chat_model=settings.default_local_model,
        default_embedding_model=settings.embedding_model,
        default_embedding_dimensions=settings.embedding_dimensions,
        timeout_seconds=settings.provider_timeout_seconds,
    )
    registry.register(
        ollama,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id=settings.default_local_model,
                display_name=settings.default_local_model,
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.CHAT}),
                input_cost_per_1k_tokens=0.0,
                output_cost_per_1k_tokens=0.0,
            ),
            ModelDescriptor(
                provider_id="ollama",
                model_id=settings.embedding_model,
                display_name=settings.embedding_model,
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=settings.embedding_dimensions,
                input_cost_per_1k_tokens=0.0,
                output_cost_per_1k_tokens=0.0,
            ),
        ],
    )
    allowed_cloud_hosts = frozenset(
        h.strip().lower() for h in settings.openai_allowed_hostnames.split(",") if h.strip()
    )
    openai = OpenAICompatibleProvider(
        base_url=settings.openai_base_url,
        api_key=settings.openai_api_key,
        default_chat_model=settings.openai_default_model,
        default_embedding_model=settings.openai_embedding_model,
        default_embedding_dimensions=settings.openai_embedding_dimensions,
        timeout_seconds=settings.provider_timeout_seconds,
        allowed_hostnames=allowed_cloud_hosts,
    )
    registry.register(
        openai,
        enabled=openai.configured,
        configured_models=[
            ModelDescriptor(
                provider_id="openai",
                model_id=settings.openai_default_model,
                display_name=settings.openai_default_model,
                locality=ProviderLocality.CLOUD,
                capabilities=frozenset({AICapability.CHAT}),
            ),
            ModelDescriptor(
                provider_id="openai",
                model_id=settings.openai_embedding_model,
                display_name=settings.openai_embedding_model,
                locality=ProviderLocality.CLOUD,
                capabilities=frozenset({AICapability.EMBEDDING}),
                embedding_dimensions=settings.openai_embedding_dimensions,
            ),
        ],
    )
    return registry


def create_app(
    settings: Settings | None = None,
    *,
    storage: StorageBackend | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    provider_registry: ProviderRegistry | None = None,
    event_bus: EventBus | None = None,
) -> FastAPI:
    """Build and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    resolved_settings.validate_production_safety()
    configure_logging(level=resolved_settings.log_level, log_format=resolved_settings.log_format)

    engine = build_engine(resolved_settings)
    session_factory = build_session_factory(engine)
    if event_bus is not None:
        active_event_bus: EventBus = event_bus
        owns_event_bus = False
    else:
        active_event_bus, owns_event_bus = build_event_bus(resolved_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting application",
            extra={
                "app_env": resolved_settings.app_env,
                "version": __version__,
                "event_bus_backend": resolved_settings.event_bus_backend,
            },
        )
        try:
            yield
        finally:
            if owns_event_bus and hasattr(active_event_bus, "close"):
                active_event_bus.close()
            engine.dispose()
            logger.info("Application shutdown complete")

    app = FastAPI(
        title=resolved_settings.app_name,
        version=__version__,
        debug=resolved_settings.debug,
        openapi_url=f"{resolved_settings.api_v1_prefix}/openapi.json",
        docs_url=f"{resolved_settings.api_v1_prefix}/docs",
        redoc_url=f"{resolved_settings.api_v1_prefix}/redoc",
        lifespan=lifespan,
    )

    app.state.settings = resolved_settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.event_bus = active_event_bus
    app.state.rate_limiter = InMemoryRateLimiter()
    app.state.storage = storage or LocalFilesystemStorage(resolved_settings.document_storage_path)
    app.state.embedding_provider = embedding_provider or _build_default_embedder(resolved_settings)
    app.state.provider_registry = provider_registry or _build_default_registry(resolved_settings)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context_middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(req_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            app_metrics.record_http_request(
                method=request.method,
                status_code=response.status_code,
                duration_ms=duration_ms,
            )
            response.headers["X-Request-ID"] = req_id
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
            logger.info(
                "HTTP request handled",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                },
            )
            return response
        finally:
            request_id_ctx.reset(token)

    register_exception_handlers(app)
    app.include_router(api_v1_router, prefix=resolved_settings.api_v1_prefix)

    @app.get("/", tags=["meta"])
    async def root() -> dict[str, str]:
        return {
            "service": resolved_settings.app_name,
            "version": __version__,
            "environment": resolved_settings.app_env,
            "docs": f"{resolved_settings.api_v1_prefix}/docs",
        }

    return app


app = create_app()
