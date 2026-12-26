"""Platform provider admin, org AI config, route preview, usage, and reindex APIs."""

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import NotFoundError, ValidationAppError
from app.core.types import AICapability, AuditOutcome
from app.modules.audit.service import AuditService
from app.modules.auth.dependencies import require_platform_admin
from app.modules.auth.models import User
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission
from app.modules.providers.models import AIUsageEvent, EmbeddingReindexJob, OrganizationAIConfig
from app.modules.providers.reindex import EmbeddingReindexService
from app.modules.providers.router_service import ModelRouterService, get_or_default_ai_config
from app.modules.providers.schemas import (
    AIUsageEventResponse,
    AIUsageListResponse,
    ModelDescriptorResponse,
    OrgAIConfigResponse,
    ProviderStatusResponse,
    ReindexJobResponse,
    ReindexRequest,
    RejectedCandidateResponse,
    RouteCandidateResponse,
    RoutePreviewRequest,
    RoutePreviewResponse,
    UpdateOrgAIConfigRequest,
)

admin_router = APIRouter(prefix="/admin/providers", tags=["providers-admin"])
org_router = APIRouter(prefix="/organizations/{org_id}/ai", tags=["ai-config"])
_audit = AuditService()


def _to_config_response(cfg: OrganizationAIConfig) -> OrgAIConfigResponse:
    return OrgAIConfigResponse(
        organization_id=cfg.organization_id,
        preferred_chat_provider=cfg.preferred_chat_provider,
        preferred_chat_model=cfg.preferred_chat_model,
        preferred_embedding_provider=cfg.preferred_embedding_provider,
        preferred_embedding_model=cfg.preferred_embedding_model,
        preferred_embedding_dimensions=cfg.preferred_embedding_dimensions,
        allowed_providers=list(cfg.allowed_providers_json or []),
        allowed_models=list(cfg.allowed_models_json or []),
        prefer_local=cfg.prefer_local,
        fallback_enabled=cfg.fallback_enabled,
        max_latency_ms=cfg.max_latency_ms,
        daily_token_limit=cfg.daily_token_limit,
    )


# ------------------------------------------------------------------
# Platform Administrator Provider Endpoints
# ------------------------------------------------------------------
@admin_router.get(
    "",
    response_model=list[ProviderStatusResponse],
    summary="List registered AI providers and cached health (platform admin only)",
)
def list_providers(
    request: Request,
    _admin: User = Depends(require_platform_admin),
) -> list[ProviderStatusResponse]:
    return [
        ProviderStatusResponse(**entry)
        for entry in request.app.state.provider_registry.list_providers()
    ]


@admin_router.post(
    "/{provider_id}/health",
    response_model=ProviderStatusResponse,
    summary="Trigger live health check for a provider (platform admin only)",
)
def check_provider_health(
    provider_id: str,
    request: Request,
    _admin: User = Depends(require_platform_admin),
) -> ProviderStatusResponse:
    registry = request.app.state.provider_registry
    if registry.get(provider_id) is None:
        raise NotFoundError("Provider not found.", code="provider_not_found")
    registry.get_health(provider_id, force_refresh=True)
    for entry in registry.list_providers():
        if entry["provider_id"] == provider_id:
            return ProviderStatusResponse(**entry)
    raise NotFoundError("Provider not found.", code="provider_not_found")


@admin_router.get(
    "/models",
    response_model=list[ModelDescriptorResponse],
    summary="List cataloged models filtered by optional provider/capability (platform admin only)",
)
def list_models(
    request: Request,
    provider_id: str | None = Query(default=None),
    capability: AICapability | None = Query(default=None),
    _admin: User = Depends(require_platform_admin),
) -> list[ModelDescriptorResponse]:
    models = request.app.state.provider_registry.list_models(
        provider_id=provider_id, capability=capability
    )
    return [
        ModelDescriptorResponse(
            provider_id=m.provider_id,
            model_id=m.model_id,
            display_name=m.display_name,
            locality=m.locality.value,
            capabilities=sorted(c.value for c in m.capabilities),
            available=m.available,
            discovered=m.discovered,
            family=m.family,
            context_window=m.context_window,
            embedding_dimensions=m.embedding_dimensions,
            input_cost_per_1k_tokens=m.input_cost_per_1k_tokens,
            output_cost_per_1k_tokens=m.output_cost_per_1k_tokens,
        )
        for m in models
    ]


@admin_router.post(
    "/{provider_id}/discover",
    response_model=list[ModelDescriptorResponse],
    summary="Discover available models from a provider (platform admin only)",
)
def discover_models(
    provider_id: str,
    request: Request,
    _admin: User = Depends(require_platform_admin),
) -> list[ModelDescriptorResponse]:
    registry = request.app.state.provider_registry
    if registry.get(provider_id) is None:
        raise NotFoundError("Provider not found.", code="provider_not_found")
    models = registry.discover_provider_models(provider_id)
    return [
        ModelDescriptorResponse(
            provider_id=m.provider_id,
            model_id=m.model_id,
            display_name=m.display_name,
            locality=m.locality.value,
            capabilities=sorted(c.value for c in m.capabilities),
            available=m.available,
            discovered=m.discovered,
            family=m.family,
            context_window=m.context_window,
            embedding_dimensions=m.embedding_dimensions,
            input_cost_per_1k_tokens=m.input_cost_per_1k_tokens,
            output_cost_per_1k_tokens=m.output_cost_per_1k_tokens,
        )
        for m in models
    ]


# ------------------------------------------------------------------
# Organization AI Configuration, Routing, Usage & Reindexing
# ------------------------------------------------------------------
@org_router.get(
    "/config",
    response_model=OrgAIConfigResponse,
    summary="Get organization AI provider/model configuration",
)
def get_org_ai_config(
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.AI_CONFIG_READ)),
    db: Session = Depends(get_db),
) -> OrgAIConfigResponse:
    settings = request.app.state.settings
    cfg = get_or_default_ai_config(
        db,
        organization_id=ctx.organization.id,
        default_local_model=settings.default_local_model,
        default_embedding_model=settings.embedding_model,
        default_embedding_dimensions=settings.embedding_dimensions,
    )
    return _to_config_response(cfg)


@org_router.put(
    "/config",
    response_model=OrgAIConfigResponse,
    summary="Update organization AI configuration (validated against provider registry)",
)
def update_org_ai_config(
    payload: UpdateOrgAIConfigRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.AI_CONFIG_UPDATE)),
    db: Session = Depends(get_db),
) -> OrgAIConfigResponse:
    registry = request.app.state.provider_registry
    allowed = list(dict.fromkeys(p.strip() for p in payload.allowed_providers if p.strip()))
    for pid in allowed:
        if registry.get(pid) is None:
            raise ValidationAppError(f"Unknown provider '{pid}'.", code="unknown_provider")
    if payload.preferred_chat_provider not in allowed:
        raise ValidationAppError(
            "preferred_chat_provider must be included in allowed_providers.",
            code="invalid_ai_config",
        )
    if payload.preferred_embedding_provider not in allowed:
        raise ValidationAppError(
            "preferred_embedding_provider must be included in allowed_providers.",
            code="invalid_ai_config",
        )

    existing = db.execute(
        select(OrganizationAIConfig).where(
            OrganizationAIConfig.organization_id == ctx.organization.id
        )
    ).scalar_one_or_none()
    if existing is None:
        existing = OrganizationAIConfig(organization_id=ctx.organization.id)
        db.add(existing)

    existing.preferred_chat_provider = payload.preferred_chat_provider
    existing.preferred_chat_model = payload.preferred_chat_model
    existing.preferred_embedding_provider = payload.preferred_embedding_provider
    existing.preferred_embedding_model = payload.preferred_embedding_model
    existing.preferred_embedding_dimensions = payload.preferred_embedding_dimensions
    existing.allowed_providers_json = allowed
    existing.allowed_models_json = list(dict.fromkeys(payload.allowed_models))
    existing.prefer_local = payload.prefer_local
    existing.fallback_enabled = payload.fallback_enabled
    existing.max_latency_ms = payload.max_latency_ms
    existing.daily_token_limit = payload.daily_token_limit
    existing.updated_by_user_id = ctx.user.id

    _audit.record(
        db,
        action="ai_config.updated",
        target_type="organization_ai_config",
        target_id=ctx.organization.id,
        organization_id=ctx.organization.id,
        actor_user_id=ctx.user.id,
        actor_email=ctx.user.email,
        outcome=AuditOutcome.SUCCESS,
        metadata={
            "preferred_chat_provider": payload.preferred_chat_provider,
            "preferred_chat_model": payload.preferred_chat_model,
            "allowed_providers": allowed,
            "fallback_enabled": payload.fallback_enabled,
        },
    )
    db.flush()
    db.commit()
    return _to_config_response(existing)


@org_router.post(
    "/route-preview",
    response_model=RoutePreviewResponse,
    summary="Inspect deterministic privacy-enforced routing decision (no prompt content)",
)
def route_preview(
    payload: RoutePreviewRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.AI_CONFIG_READ)),
    db: Session = Depends(get_db),
) -> RoutePreviewResponse:
    settings = request.app.state.settings
    cfg = get_or_default_ai_config(
        db,
        organization_id=ctx.organization.id,
        default_local_model=settings.default_local_model,
        default_embedding_model=settings.embedding_model,
        default_embedding_dimensions=settings.embedding_dimensions,
    )
    router_svc = ModelRouterService(
        registry=request.app.state.provider_registry,
        max_retries=settings.provider_max_retries,
    )
    decision = router_svc.route(
        organization=ctx.organization,
        config=cfg,
        capability=payload.capability,
        classification=payload.classification,
    )
    return RoutePreviewResponse(
        decision_id=decision.decision_id,
        capability=decision.capability.value,
        selected=(
            RouteCandidateResponse(
                provider_id=decision.selected.provider_id,
                model_id=decision.selected.model_id,
                locality=decision.selected.locality.value,
            )
            if decision.selected
            else None
        ),
        fallback_chain=[
            RouteCandidateResponse(
                provider_id=c.provider_id, model_id=c.model_id, locality=c.locality.value
            )
            for c in decision.fallback_chain
        ],
        cloud_permitted=decision.cloud_permitted,
        policy_name=decision.policy_name,
        policy_reason=decision.policy_reason,
        classification=decision.classification,
        rejected_candidates=[
            RejectedCandidateResponse(
                provider_id=r.provider_id, model_id=r.model_id, reason=r.reason
            )
            for r in decision.rejected_candidates
        ],
    )


@org_router.get(
    "/usage",
    response_model=AIUsageListResponse,
    summary="Query organization-scoped AI usage events and known aggregates",
)
def list_usage(
    provider_id: str | None = Query(default=None),
    model_id: str | None = Query(default=None),
    capability: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.AI_USAGE_READ)),
    db: Session = Depends(get_db),
) -> AIUsageListResponse:
    filters = [AIUsageEvent.organization_id == ctx.organization.id]
    if provider_id:
        filters.append(AIUsageEvent.provider_id == provider_id)
    if model_id:
        filters.append(AIUsageEvent.model_id == model_id)
    if capability:
        filters.append(AIUsageEvent.capability == capability)

    total = int(db.execute(select(func.count(AIUsageEvent.id)).where(*filters)).scalar_one())
    tok_sum = int(
        db.execute(
            select(func.coalesce(func.sum(AIUsageEvent.total_tokens), 0)).where(*filters)
        ).scalar_one()
    )
    cost_sum = float(
        db.execute(
            select(func.coalesce(func.sum(AIUsageEvent.estimated_cost_usd), 0.0)).where(*filters)
        ).scalar_one()
    )
    items = (
        db.execute(
            select(AIUsageEvent)
            .where(*filters)
            .order_by(AIUsageEvent.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return AIUsageListResponse(
        items=[AIUsageEventResponse.model_validate(i, from_attributes=True) for i in items],
        total=total,
        total_tokens_known=tok_sum,
        estimated_cost_usd_known=round(cost_sum, 8),
        limit=limit,
        offset=offset,
    )


@org_router.get(
    "/embedding-status",
    summary="Inspect embedding space compatibility against org target model",
)
def get_embedding_status(
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.AI_CONFIG_READ)),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    cfg = get_or_default_ai_config(
        db,
        organization_id=ctx.organization.id,
        default_local_model=settings.default_local_model,
        default_embedding_model=settings.embedding_model,
        default_embedding_dimensions=settings.embedding_dimensions,
    )
    svc = EmbeddingReindexService(registry=request.app.state.provider_registry)
    return svc.compatibility_status(
        db,
        organization_id=ctx.organization.id,
        target_provider=cfg.preferred_embedding_provider,
        target_model=cfg.preferred_embedding_model,
        target_dimensions=cfg.preferred_embedding_dimensions,
    )


@org_router.post(
    "/reindex",
    response_model=ReindexJobResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Run controlled reindex into a target embedding model space",
)
def trigger_reindex(
    payload: ReindexRequest,
    request: Request,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.AI_REINDEX)),
    db: Session = Depends(get_db),
) -> ReindexJobResponse:
    settings = request.app.state.settings
    cfg = get_or_default_ai_config(
        db,
        organization_id=ctx.organization.id,
        default_local_model=settings.default_local_model,
        default_embedding_model=settings.embedding_model,
        default_embedding_dimensions=settings.embedding_dimensions,
    )
    svc = EmbeddingReindexService(registry=request.app.state.provider_registry)
    job = svc.run_reindex(
        db,
        organization=ctx.organization,
        config=cfg,
        target_provider=payload.target_provider,
        target_model=payload.target_model,
        target_dimensions=payload.target_dimensions,
        requested_by_user_id=ctx.user.id,
        classification=payload.classification,
    )
    return ReindexJobResponse.model_validate(job, from_attributes=True)


@org_router.get(
    "/reindex-jobs",
    response_model=list[ReindexJobResponse],
    summary="List embedding reindex jobs for the organization",
)
def list_reindex_jobs(
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.AI_CONFIG_READ)),
    db: Session = Depends(get_db),
) -> list[ReindexJobResponse]:
    jobs = (
        db.execute(
            select(EmbeddingReindexJob)
            .where(EmbeddingReindexJob.organization_id == ctx.organization.id)
            .order_by(EmbeddingReindexJob.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [ReindexJobResponse.model_validate(j, from_attributes=True) for j in jobs]
