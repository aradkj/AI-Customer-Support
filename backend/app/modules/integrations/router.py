"""REST APIs for integrations, secret rotation, retries & bounded inbound webhook verification."""

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import AppError
from app.modules.integrations.models import IntegrationInstance, WebhookDelivery
from app.modules.integrations.schemas import (
    CreateIntegrationRequest,
    DeliveryMetricsResponse,
    InboundWebhookResult,
    IntegrationResponse,
    RotateSecretRequest,
    TriggerTestEventRequest,
    UpdateIntegrationRequest,
    WebhookDeliveryResponse,
)
from app.modules.integrations.service import IntegrationService
from app.modules.organizations.dependencies import OrgAccessContext, require_org_permission
from app.modules.organizations.permissions import Permission

router = APIRouter(prefix="/organizations/{org_id}/integrations", tags=["integrations"])


@router.get(
    "",
    response_model=list[IntegrationResponse],
    summary="List organization integrations (secrets never exposed)",
)
def list_integrations(
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_READ)),
    db: Session = Depends(get_db),
) -> list[IntegrationResponse]:
    rows = (
        db.execute(
            select(IntegrationInstance)
            .where(IntegrationInstance.organization_id == ctx.organization.id)
            .order_by(IntegrationInstance.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [IntegrationResponse.model_validate(r, from_attributes=True) for r in rows]


@router.post(
    "",
    response_model=IntegrationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an organization integration",
)
def create_integration(
    payload: CreateIntegrationRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_MANAGE)),
    db: Session = Depends(get_db),
) -> IntegrationResponse:
    inst = IntegrationService().create_instance(
        db,
        organization_id=ctx.organization.id,
        actor=ctx.user,
        provider_type=payload.provider_type,
        name=payload.name,
        endpoint_url=payload.endpoint_url,
        signing_secret=payload.signing_secret,
        subscribed_events=payload.subscribed_events,
        config=payload.config,
    )
    return IntegrationResponse.model_validate(inst, from_attributes=True)


@router.get(
    "/deliveries/metrics",
    response_model=DeliveryMetricsResponse,
    summary="Bounded tenant-safe webhook delivery operational metrics",
)
def get_delivery_metrics(
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_READ)),
    db: Session = Depends(get_db),
) -> DeliveryMetricsResponse:
    metrics = IntegrationService().get_delivery_metrics(db, organization_id=ctx.organization.id)
    return DeliveryMetricsResponse(**metrics)


@router.get(
    "/{integration_id}",
    response_model=IntegrationResponse,
    summary="Retrieve integration details",
)
def get_integration(
    integration_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_READ)),
    db: Session = Depends(get_db),
) -> IntegrationResponse:
    inst = IntegrationService().get_instance(
        db, organization_id=ctx.organization.id, integration_id=integration_id
    )
    return IntegrationResponse.model_validate(inst, from_attributes=True)


@router.patch(
    "/{integration_id}",
    response_model=IntegrationResponse,
    summary="Update an organization integration",
)
def update_integration(
    integration_id: str,
    payload: UpdateIntegrationRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_MANAGE)),
    db: Session = Depends(get_db),
) -> IntegrationResponse:
    inst = IntegrationService().update_instance(
        db,
        organization_id=ctx.organization.id,
        integration_id=integration_id,
        actor=ctx.user,
        name=payload.name,
        status=payload.status,
        endpoint_url=payload.endpoint_url,
        signing_secret=payload.signing_secret,
        subscribed_events=payload.subscribed_events,
        config=payload.config,
    )
    return IntegrationResponse.model_validate(inst, from_attributes=True)


@router.post(
    "/{integration_id}/rotate-secret",
    summary="Rotate webhook signing secret (returns plaintext secret once)",
)
def rotate_integration_secret(
    integration_id: str,
    payload: RotateSecretRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_MANAGE)),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    inst, new_secret = IntegrationService().rotate_secret(
        db,
        organization_id=ctx.organization.id,
        integration_id=integration_id,
        actor=ctx.user,
        new_secret=payload.signing_secret,
    )
    return {
        "integration": IntegrationResponse.model_validate(inst, from_attributes=True),
        "signing_secret": new_secret,
    }


@router.delete(
    "/{integration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an organization integration",
)
def delete_integration(
    integration_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_MANAGE)),
    db: Session = Depends(get_db),
) -> None:
    IntegrationService().delete_instance(
        db,
        organization_id=ctx.organization.id,
        integration_id=integration_id,
        actor=ctx.user,
    )


@router.post(
    "/{integration_id}/health",
    response_model=IntegrationResponse,
    summary="Check integration health & SSRF policy",
)
def check_integration_health(
    integration_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_MANAGE)),
    db: Session = Depends(get_db),
) -> IntegrationResponse:
    inst = IntegrationService().check_health(
        db, organization_id=ctx.organization.id, integration_id=integration_id
    )
    return IntegrationResponse.model_validate(inst, from_attributes=True)


@router.get(
    "/{integration_id}/deliveries",
    response_model=list[WebhookDeliveryResponse],
    summary="List recent webhook deliveries for an integration",
)
def list_deliveries(
    integration_id: str,
    limit: int = Query(default=25, ge=1, le=100),
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_READ)),
    db: Session = Depends(get_db),
) -> list[WebhookDeliveryResponse]:
    IntegrationService().get_instance(
        db, organization_id=ctx.organization.id, integration_id=integration_id
    )
    rows = (
        db.execute(
            select(WebhookDelivery)
            .where(
                WebhookDelivery.organization_id == ctx.organization.id,
                WebhookDelivery.integration_id == integration_id,
            )
            .order_by(WebhookDelivery.created_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return [WebhookDeliveryResponse.model_validate(r, from_attributes=True) for r in rows]


@router.post(
    "/{integration_id}/deliveries/{delivery_id}/retry",
    response_model=WebhookDeliveryResponse,
    summary="Atomically retry a due failed webhook delivery using the original payload",
)
def retry_delivery(
    integration_id: str,
    delivery_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_MANAGE)),
    db: Session = Depends(get_db),
) -> WebhookDeliveryResponse:
    delivery = IntegrationService().retry_delivery(
        db,
        organization_id=ctx.organization.id,
        integration_id=integration_id,
        delivery_id=delivery_id,
        actor=ctx.user,
        force=False,
    )
    return WebhookDeliveryResponse.model_validate(delivery, from_attributes=True)


@router.post(
    "/{integration_id}/deliveries/{delivery_id}/force-retry",
    response_model=WebhookDeliveryResponse,
    summary="Audited manual force-retry overriding next_retry_at (respects max_attempts)",
)
def force_retry_delivery(
    integration_id: str,
    delivery_id: str,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_MANAGE)),
    db: Session = Depends(get_db),
) -> WebhookDeliveryResponse:
    delivery = IntegrationService().retry_delivery(
        db,
        organization_id=ctx.organization.id,
        integration_id=integration_id,
        delivery_id=delivery_id,
        actor=ctx.user,
        force=True,
    )
    return WebhookDeliveryResponse.model_validate(delivery, from_attributes=True)


@router.post(
    "/{integration_id}/test-event",
    response_model=WebhookDeliveryResponse,
    summary="Dispatch a bounded test event through an integration",
)
def trigger_test_event(
    integration_id: str,
    payload: TriggerTestEventRequest,
    ctx: OrgAccessContext = Depends(require_org_permission(Permission.INTEGRATION_MANAGE)),
    db: Session = Depends(get_db),
) -> WebhookDeliveryResponse:
    delivery = IntegrationService().dispatch_event(
        db,
        organization_id=ctx.organization.id,
        integration_id=integration_id,
        event_type=payload.event_type,
        payload={"triggered_by": ctx.user.id, "test": True},
        idempotency_key=payload.idempotency_key,
    )
    return WebhookDeliveryResponse.model_validate(delivery, from_attributes=True)


@router.post(
    "/{integration_id}/inbound",
    response_model=InboundWebhookResult,
    summary="Receive bounded, HMAC-signed, replay-protected inbound webhook event",
)
async def receive_inbound_webhook(
    org_id: str,
    integration_id: str,
    request: Request,
    x_webhook_secret: str = Header(default=""),
    x_webhook_timestamp: str = Header(default=""),
    x_signature_256: str = Header(default=""),
    x_webhook_nonce: str = Header(default=""),
    db: Session = Depends(get_db),
) -> InboundWebhookResult:
    max_bytes = get_settings().webhook_max_body_bytes
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise AppError(
                f"Webhook payload exceeds maximum size of {max_bytes} bytes.",
                code="webhook_payload_too_large",
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        chunks.append(chunk)
    body = b"".join(chunks)

    result = IntegrationService().verify_and_record_inbound(
        db,
        organization_id=org_id,
        integration_id=integration_id,
        shared_secret=x_webhook_secret,
        timestamp=x_webhook_timestamp,
        signature=x_signature_256,
        nonce=x_webhook_nonce,
        body=body,
    )
    return InboundWebhookResult(**result)
