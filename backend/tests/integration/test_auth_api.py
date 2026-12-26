"""Integration tests for authentication and current-user endpoints."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.types import UserStatus
from app.modules.auth.models import RefreshToken, User
from tests.conftest import auth_headers, register_and_login


@pytest.mark.integration
def test_register_login_me_and_profile_update(client: TestClient) -> None:
    session_data = register_and_login(client, email="Alice@Example.com", full_name="Alice Example")
    token = str(session_data["access_token"])

    # Duplicate registration is rejected
    dup = client.post(
        "/api/v1/auth/register",
        json={"email": "alice@example.com", "password": "StrongPassword123!"},
    )
    assert dup.status_code == 409

    me = client.get("/api/v1/users/me", headers=auth_headers(token))
    assert me.status_code == 200
    assert me.json()["email"] == "alice@example.com"
    assert "password_hash" not in me.json()

    updated = client.patch(
        "/api/v1/users/me",
        headers=auth_headers(token),
        json={"full_name": "Alice Updated"},
    )
    assert updated.status_code == 200
    assert updated.json()["full_name"] == "Alice Updated"


@pytest.mark.integration
def test_invalid_login_and_inactive_user_return_indistinguishable_401(
    client: TestClient, db_session: Session
) -> None:
    register_and_login(client, email="bob@example.com")

    wrong_pw = client.post(
        "/api/v1/auth/login",
        json={"email": "bob@example.com", "password": "WrongPassword999!"},
    )
    unknown_user = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword999!"},
    )
    assert wrong_pw.status_code == 401
    assert unknown_user.status_code == 401
    assert wrong_pw.json()["error"]["message"] == unknown_user.json()["error"]["message"]

    # Suspend user
    user = db_session.execute(select(User).where(User.email == "bob@example.com")).scalar_one()
    user.status = UserStatus.SUSPENDED.value
    db_session.commit()

    suspended_login = client.post(
        "/api/v1/auth/login",
        json={"email": "bob@example.com", "password": "StrongPassword123!"},
    )
    assert suspended_login.status_code == 401
    assert suspended_login.json()["error"]["message"] == wrong_pw.json()["error"]["message"]


@pytest.mark.security
def test_refresh_token_rotation_and_replay_detection(
    client: TestClient, db_session: Session
) -> None:
    login = register_and_login(client, email="carol@example.com")
    refresh_1 = str(login["refresh_token"])

    # Tokens stored hashed, never plaintext
    stored = db_session.execute(select(RefreshToken)).scalars().all()
    assert len(stored) == 1
    assert stored[0].token_hash != refresh_1

    rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
    assert rotated.status_code == 200
    refresh_2 = str(rotated.json()["refresh_token"])
    assert refresh_2 != refresh_1

    # Replaying refresh_1 must fail AND revoke the entire family (invalidating refresh_2 too)
    replay = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "refresh_token_reused"

    after_replay = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_2})
    assert after_replay.status_code == 401


@pytest.mark.integration
def test_logout_and_change_password_revoke_refresh_tokens(client: TestClient) -> None:
    login = register_and_login(client, email="dave@example.com")
    token = str(login["access_token"])
    refresh = str(login["refresh_token"])

    out = client.post("/api/v1/auth/logout", json={"refresh_token": refresh})
    assert out.status_code == 204
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": refresh}).status_code == 401

    login2 = client.post(
        "/api/v1/auth/login",
        json={"email": "dave@example.com", "password": "StrongPassword123!"},
    ).json()
    token2 = str(login2["access_token"])
    refresh2 = str(login2["refresh_token"])

    changed = client.post(
        "/api/v1/users/me/password",
        headers=auth_headers(token2),
        json={"current_password": "StrongPassword123!", "new_password": "NewStrongPassword456!"},
    )
    assert changed.status_code == 204
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": refresh2}).status_code == 401
    assert token  # old login token variable referenced cleanly
