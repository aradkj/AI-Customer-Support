"""Unit/service tests for atomic single-use refresh-token rotation and replay handling."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import UnauthorizedError
from app.core.security import hash_token
from app.core.types import UserStatus
from app.modules.auth.models import RefreshToken, User
from app.modules.auth.service import AuthService


@pytest.mark.unit
def test_atomic_refresh_preserves_family_and_sets_replaced_by(
    client: TestClient, db_session: Session
) -> None:
    service = AuthService(settings=client.app.state.settings)  # type: ignore[attr-defined]
    service.register(
        db_session,
        email="atomic1@example.com",
        password="StrongPassword123!",
        full_name="Atomic One",
    )
    _, raw_1, _, _ = service.login(
        db_session, email="atomic1@example.com", password="StrongPassword123!"
    )

    _, raw_2, _, _ = service.refresh(db_session, raw_refresh_token=raw_1)

    tok1 = db_session.execute(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_1))
    ).scalar_one()
    tok2 = db_session.execute(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_2))
    ).scalar_one()

    assert tok1.revoked_at is not None
    assert tok1.replaced_by_token_id == tok2.id
    assert tok2.family_id == tok1.family_id
    assert tok2.revoked_at is None


@pytest.mark.unit
def test_expired_refresh_token_cannot_be_rotated_and_creates_no_replacement(
    client: TestClient, db_session: Session
) -> None:
    service = AuthService(settings=client.app.state.settings)  # type: ignore[attr-defined]
    service.register(
        db_session,
        email="expired@example.com",
        password="StrongPassword123!",
        full_name="Expired User",
    )
    _, raw_1, _, _ = service.login(
        db_session, email="expired@example.com", password="StrongPassword123!"
    )

    tok1 = db_session.execute(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_1))
    ).scalar_one()
    tok1.expires_at = datetime.now(UTC) - timedelta(seconds=5)
    db_session.commit()

    with pytest.raises(UnauthorizedError) as exc_info:
        service.refresh(db_session, raw_refresh_token=raw_1)
    assert exc_info.value.code == "refresh_token_expired"

    all_tokens = (
        db_session.execute(select(RefreshToken).where(RefreshToken.family_id == tok1.family_id))
        .scalars()
        .all()
    )
    assert len(all_tokens) == 1
    assert all_tokens[0].revoked_at is not None


@pytest.mark.unit
def test_inactive_user_cannot_refresh_and_family_is_revoked(
    client: TestClient, db_session: Session
) -> None:
    service = AuthService(settings=client.app.state.settings)  # type: ignore[attr-defined]
    user = service.register(
        db_session,
        email="inactive-refresh@example.com",
        password="StrongPassword123!",
        full_name="Inactive User",
    )
    _, raw_1, _, _ = service.login(
        db_session, email="inactive-refresh@example.com", password="StrongPassword123!"
    )
    db_user = db_session.get(User, user.id)
    assert db_user is not None
    db_user.status = UserStatus.SUSPENDED.value
    db_session.commit()

    with pytest.raises(UnauthorizedError) as exc_info:
        service.refresh(db_session, raw_refresh_token=raw_1)
    assert exc_info.value.code == "account_inactive"

    tokens = (
        db_session.execute(select(RefreshToken).where(RefreshToken.user_id == user.id))
        .scalars()
        .all()
    )
    assert len(tokens) == 1
    assert tokens[0].revoked_at is not None


@pytest.mark.unit
def test_rollback_during_rotation_leaves_no_partial_replacement(
    client: TestClient, db_session: Session
) -> None:
    service = AuthService(settings=client.app.state.settings)  # type: ignore[attr-defined]
    user = service.register(
        db_session,
        email="rollback@example.com",
        password="StrongPassword123!",
        full_name="Rollback User",
    )
    _, raw_1, _, _ = service.login(
        db_session, email="rollback@example.com", password="StrongPassword123!"
    )

    with patch.object(service._audit, "record", side_effect=RuntimeError("simulated crash")):
        with pytest.raises(RuntimeError, match="simulated crash"):
            service.refresh(db_session, raw_refresh_token=raw_1)
        db_session.rollback()

    tokens = (
        db_session.execute(select(RefreshToken).where(RefreshToken.user_id == user.id))
        .scalars()
        .all()
    )
    assert len(tokens) == 1
    assert tokens[0].revoked_at is None
    assert tokens[0].replaced_by_token_id is None

    # Original token remains usable once after the aborted transaction rolled back.
    _, raw_2, _, _ = service.refresh(db_session, raw_refresh_token=raw_1)
    assert raw_2 != raw_1
