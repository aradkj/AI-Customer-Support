"""Integration tests for organization invitation lifecycle and abuse prevention."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.tenant import apply_db_tenant_context
from app.modules.organizations.models import OrganizationInvitation
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.integration
def test_invitation_lifecycle_and_security_checks(client: TestClient, db_session: Session) -> None:
    owner = register_and_login(client, email="owner@inv.example.com")
    invitee = register_and_login(client, email="invitee@inv.example.com")
    stranger = register_and_login(client, email="stranger@inv.example.com")
    owner_tok = str(owner["access_token"])
    invitee_tok = str(invitee["access_token"])
    stranger_tok = str(stranger["access_token"])

    org = create_org(client, token=owner_tok, name="Invite Org", slug="invite-org")
    org_id = str(org["id"])

    # Cannot invite someone as owner directly
    bad_role = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth_headers(owner_tok),
        json={"email": "invitee@inv.example.com", "role": "owner"},
    )
    assert bad_role.status_code == 403

    created = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth_headers(owner_tok),
        json={"email": "invitee@inv.example.com", "role": "support_agent"},
    )
    assert created.status_code == 201
    payload = created.json()
    raw_token = payload["invitation_token"]
    inv_id = payload["invitation"]["id"]
    assert payload["email_sent"] is False  # honest fallback when provider unconfigured

    # Token is stored hashed, never raw (bind org tenant context for PostgreSQL RLS).
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    row = db_session.execute(
        select(OrganizationInvitation).where(OrganizationInvitation.id == inv_id)
    ).scalar_one()
    assert row.token_hash != raw_token

    # Duplicate pending invitation rejected
    dup = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth_headers(owner_tok),
        json={"email": "invitee@inv.example.com", "role": "viewer"},
    )
    assert dup.status_code == 409

    # Stranger with wrong email cannot accept
    mismatch = client.post(
        "/api/v1/invitations/accept",
        headers=auth_headers(stranger_tok),
        json={"token": raw_token},
    )
    assert mismatch.status_code == 403

    # Valid accept succeeds
    accepted = client.post(
        "/api/v1/invitations/accept",
        headers=auth_headers(invitee_tok),
        json={"token": raw_token},
    )
    assert accepted.status_code == 200
    assert accepted.json()["role"] == "support_agent"

    # Re-accepting used invitation rejected
    reuse = client.post(
        "/api/v1/invitations/accept",
        headers=auth_headers(invitee_tok),
        json={"token": raw_token},
    )
    assert reuse.status_code == 409

    # Revoke and expire checks
    second = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth_headers(owner_tok),
        json={"email": "second@inv.example.com", "role": "viewer"},
    ).json()
    revoked = client.post(
        f"/api/v1/organizations/{org_id}/invitations/{second['invitation']['id']}/revoke",
        headers=auth_headers(owner_tok),
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"

    third = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth_headers(owner_tok),
        json={"email": "stranger@inv.example.com", "role": "viewer"},
    ).json()
    apply_db_tenant_context(db_session, org_id=org_id, bypass_rls=False)
    inv3 = db_session.execute(
        select(OrganizationInvitation).where(OrganizationInvitation.id == third["invitation"]["id"])
    ).scalar_one()
    inv3.expires_at = datetime.now(UTC) - timedelta(minutes=5)
    db_session.commit()

    expired = client.post(
        "/api/v1/invitations/accept",
        headers=auth_headers(stranger_tok),
        json={"token": third["invitation_token"]},
    )
    assert expired.status_code == 409
    assert expired.json()["error"]["code"] == "invitation_expired"
