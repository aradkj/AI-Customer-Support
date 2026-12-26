"""Authentication and current-user API endpoints."""

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.tenant import apply_db_tenant_context
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import User
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPairResponse,
    UpdateProfileRequest,
    UserMembershipSummary,
    UserResponse,
)
from app.modules.auth.service import AuthService
from app.modules.organizations.models import Organization, OrganizationMembership

router = APIRouter(tags=["auth"])
users_router = APIRouter(prefix="/users", tags=["users"])


def _get_auth_service(request: Request) -> AuthService:
    return AuthService(settings=request.app.state.settings)


def _check_auth_rate_limit(request: Request, action: str) -> None:
    settings = request.app.state.settings
    client_ip = request.client.host if request.client else "unknown"
    request.app.state.rate_limiter.check(
        f"auth:{action}:{client_ip}",
        max_requests=settings.auth_rate_limit_requests,
        window_seconds=settings.auth_rate_limit_window_seconds,
    )


@router.post(
    "/auth/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user account",
)
def register(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    _check_auth_rate_limit(request, "register")
    service = _get_auth_service(request)
    return service.register(
        db,
        email=str(payload.email),
        password=payload.password,
        full_name=payload.full_name,
    )


@router.post(
    "/auth/login",
    response_model=TokenPairResponse,
    summary="Authenticate and issue access/refresh tokens",
)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenPairResponse:
    _check_auth_rate_limit(request, "login")
    service = _get_auth_service(request)
    access_token, refresh_token, expires_in, user = service.login(
        db, email=str(payload.email), password=payload.password
    )
    return TokenPairResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/auth/refresh",
    response_model=TokenPairResponse,
    summary="Rotate refresh token and issue a new token pair",
)
def refresh_tokens(
    payload: RefreshRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenPairResponse:
    _check_auth_rate_limit(request, "refresh")
    service = _get_auth_service(request)
    access_token, new_refresh, expires_in, user = service.refresh(
        db, raw_refresh_token=payload.refresh_token
    )
    return TokenPairResponse(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the active refresh token family",
)
def logout(
    payload: LogoutRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    service = _get_auth_service(request)
    service.logout(db, raw_refresh_token=payload.refresh_token, actor_user=None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@users_router.get("/me", response_model=UserResponse, summary="Get current authenticated user")
def get_me(current_user: User = Depends(get_current_user)) -> User:
    return current_user


@users_router.patch("/me", response_model=UserResponse, summary="Update permitted profile fields")
def update_me(
    payload: UpdateProfileRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    service = _get_auth_service(request)
    return service.update_profile(db, user=current_user, full_name=payload.full_name)


@users_router.post(
    "/me/password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Change current user password and revoke refresh tokens",
)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    service = _get_auth_service(request)
    service.change_password(
        db,
        user=current_user,
        current_password=payload.current_password,
        new_password=payload.new_password,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@users_router.get(
    "/me/memberships",
    response_model=list[UserMembershipSummary],
    summary="List all organization memberships for the current user",
)
def list_my_memberships(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[UserMembershipSummary]:
    # Reading the caller's own membership list spans orgs by design.
    apply_db_tenant_context(db, org_id="", bypass_rls=True)
    rows = db.execute(
        select(OrganizationMembership, Organization)
        .join(Organization, Organization.id == OrganizationMembership.organization_id)
        .where(OrganizationMembership.user_id == current_user.id)
        .order_by(Organization.name.asc())
    ).all()
    return [
        UserMembershipSummary(
            organization_id=org.id,
            organization_name=org.name,
            organization_slug=org.slug,
            organization_status=org.status,
            role=membership.role,
            membership_status=membership.status,
            accepted_at=membership.accepted_at,
        )
        for membership, org in rows
    ]
