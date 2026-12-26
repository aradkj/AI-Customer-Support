"""FastAPI dependencies for authentication and platform-level authorization."""

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import ForbiddenError, UnauthorizedError
from app.core.security import decode_access_token
from app.core.types import PlatformRole, UserStatus
from app.modules.auth.models import User

_bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Authenticate request via Bearer JWT and verify the account is active."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Authentication required.", code="missing_credentials")

    payload = decode_access_token(credentials.credentials, request.app.state.settings)
    user_id = payload.get("sub")
    if not isinstance(user_id, str) or not user_id:
        raise UnauthorizedError("Invalid token subject.", code="invalid_token")

    user = db.get(User, user_id)
    if user is None:
        raise UnauthorizedError("Account not found.", code="invalid_token")
    if user.status != UserStatus.ACTIVE.value:
        raise UnauthorizedError("Account is not active.", code="account_inactive")
    return user


def require_platform_admin(current_user: User = Depends(get_current_user)) -> User:
    """Ensure the authenticated user holds platform-level administrator privileges."""
    if current_user.platform_role != PlatformRole.PLATFORM_ADMIN.value:
        raise ForbiddenError("Platform administrator privileges required.")
    return current_user
