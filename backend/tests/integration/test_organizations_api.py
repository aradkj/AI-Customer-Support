"""Integration tests for organization lifecycle, policy, ownership transfer, and audit."""

import pytest
from fastapi.testclient import TestClient

from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.integration
def test_organization_crud_policy_lifecycle_and_audit(client: TestClient) -> None:
    owner = register_and_login(client, email="owner@acme.example.com", full_name="Owner")
    token = str(owner["access_token"])

    org = create_org(
        client,
        token=token,
        name="Acme Corp",
        slug="acme-corp",
        policy="LOCAL_ONLY",
    )
    org_id = str(org["id"])

    # Duplicate slug rejected
    dup = client.post(
        "/api/v1/organizations",
        headers=auth_headers(token),
        json={"name": "Acme 2", "slug": "acme-corp"},
    )
    assert dup.status_code == 409

    # Protected policy keys cannot be modified via generic settings PATCH
    bad_patch = client.patch(
        f"/api/v1/organizations/{org_id}",
        headers=auth_headers(token),
        json={"settings": {"allow_redacted_cloud_fallback": True}},
    )
    assert bad_patch.status_code == 400

    # Update name & benign settings
    patched = client.patch(
        f"/api/v1/organizations/{org_id}",
        headers=auth_headers(token),
        json={"name": "Acme Support", "settings": {"timezone": "UTC"}},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Acme Support"

    # Evaluate LOCAL_ONLY blocks cloud
    eval_local = client.post(
        f"/api/v1/organizations/{org_id}/policy/evaluate",
        headers=auth_headers(token),
        json={"data_categories": ["general"]},
    )
    assert eval_local.status_code == 200
    assert eval_local.json()["allow_cloud"] is False

    # Switch to HYBRID_WITH_DATA_RESTRICTIONS
    updated_policy = client.put(
        f"/api/v1/organizations/{org_id}/policy",
        headers=auth_headers(token),
        json={
            "data_transfer_policy": "HYBRID_WITH_DATA_RESTRICTIONS",
            "restricted_data_categories": ["pii", "financial"],
            "allow_redacted_cloud_fallback": True,
        },
    )
    assert updated_policy.status_code == 200

    eval_pii = client.post(
        f"/api/v1/organizations/{org_id}/policy/evaluate",
        headers=auth_headers(token),
        json={"data_categories": ["pii"]},
    )
    assert eval_pii.json()["allow_cloud"] is True
    assert eval_pii.json()["requires_redaction"] is True

    # Deactivate and reactivate
    deact = client.post(
        f"/api/v1/organizations/{org_id}/deactivate",
        headers=auth_headers(token),
    )
    assert deact.status_code == 200
    assert deact.json()["status"] == "deactivated"

    # Deactivated org blocks normal mutation
    blocked_patch = client.patch(
        f"/api/v1/organizations/{org_id}",
        headers=auth_headers(token),
        json={"name": "Should Fail"},
    )
    assert blocked_patch.status_code == 403

    react = client.post(
        f"/api/v1/organizations/{org_id}/reactivate",
        headers=auth_headers(token),
    )
    assert react.status_code == 200
    assert react.json()["status"] == "active"

    # Audit events recorded
    audit = client.get(
        f"/api/v1/organizations/{org_id}/audit-events",
        headers=auth_headers(token),
    )
    assert audit.status_code == 200
    actions = {item["action"] for item in audit.json()["items"]}
    assert "organization.created" in actions
    assert "organization.updated" in actions
    assert "organization.policy_updated" in actions
    assert "organization.deactivated" in actions
    assert "organization.reactivated" in actions


@pytest.mark.integration
def test_ownership_transfer_and_last_owner_protection(client: TestClient) -> None:
    owner = register_and_login(client, email="owner@transfer.example.com")
    member = register_and_login(client, email="admin@transfer.example.com")
    owner_tok = str(owner["access_token"])
    member_tok = str(member["access_token"])

    org = create_org(client, token=owner_tok, name="Transfer Org", slug="transfer-org")
    org_id = str(org["id"])

    # Owner cannot revoke themselves while last active owner
    members = client.get(
        f"/api/v1/organizations/{org_id}/members",
        headers=auth_headers(owner_tok),
    ).json()["items"]
    owner_membership_id = members[0]["id"]
    revoke_last = client.post(
        f"/api/v1/organizations/{org_id}/members/{owner_membership_id}/revoke",
        headers=auth_headers(owner_tok),
    )
    assert revoke_last.status_code == 409
    assert revoke_last.json()["error"]["code"] == "last_owner_protected"

    # Invite and accept as org_admin
    inv = client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        headers=auth_headers(owner_tok),
        json={"email": "admin@transfer.example.com", "role": "org_admin"},
    ).json()
    acc = client.post(
        "/api/v1/invitations/accept",
        headers=auth_headers(member_tok),
        json={"token": inv["invitation_token"]},
    )
    assert acc.status_code == 200

    # Transfer ownership to member
    transferred = client.post(
        f"/api/v1/organizations/{org_id}/transfer-ownership",
        headers=auth_headers(owner_tok),
        json={"new_owner_user_id": member["user"]["id"]},  # type: ignore[index]
    )
    assert transferred.status_code == 200
    assert transferred.json()["role"] == "owner"

    # Previous owner is now org_admin and cannot transfer ownership again
    denied = client.post(
        f"/api/v1/organizations/{org_id}/transfer-ownership",
        headers=auth_headers(owner_tok),
        json={"new_owner_user_id": owner["user"]["id"]},  # type: ignore[index]
    )
    assert denied.status_code == 403
