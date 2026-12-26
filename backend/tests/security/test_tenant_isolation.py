"""Dedicated multi-tenant isolation and privilege-escalation security tests."""

import pytest
from fastapi.testclient import TestClient

from app.core.tenant import get_current_org_id, tenant_scope
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.security
def test_cross_tenant_access_fails_closed(client: TestClient) -> None:
    alice = register_and_login(client, email="alice@org-a.example.com")
    bob = register_and_login(client, email="bob@org-b.example.com")
    alice_tok = str(alice["access_token"])
    bob_tok = str(bob["access_token"])

    org_a = create_org(client, token=alice_tok, name="Org A", slug="org-a")
    org_b = create_org(client, token=bob_tok, name="Org B", slug="org-b")
    org_a_id = str(org_a["id"])
    org_b_id = str(org_b["id"])

    # Bob creates a member invitation in Org B
    inv_b = client.post(
        f"/api/v1/organizations/{org_b_id}/invitations",
        headers=auth_headers(bob_tok),
        json={"email": "helper@org-b.example.com", "role": "viewer"},
    ).json()
    org_b_members = client.get(
        f"/api/v1/organizations/{org_b_id}/members",
        headers=auth_headers(bob_tok),
    ).json()["items"]
    bob_membership_id = org_b_members[0]["id"]

    # Unauthenticated access rejected
    assert client.get(f"/api/v1/organizations/{org_b_id}").status_code == 401

    # Alice cannot read, update, deactivate, or enumerate Org B
    assert (
        client.get(f"/api/v1/organizations/{org_b_id}", headers=auth_headers(alice_tok)).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/v1/organizations/{org_b_id}",
            headers=auth_headers(alice_tok),
            json={"name": "Hacked"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_b_id}/deactivate",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/members",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/members/{bob_membership_id}",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/invitations",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_b_id}/invitations/{inv_b['invitation']['id']}/revoke",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b_id}/audit-events",
            headers=auth_headers(alice_tok),
        ).status_code
        == 403
    )

    # Alice's list only contains Org A
    alice_orgs = client.get("/api/v1/organizations", headers=auth_headers(alice_tok)).json()[
        "items"
    ]
    assert [o["id"] for o in alice_orgs] == [org_a_id]

    # Unauthorized / unknown org ID fails closed (404)
    assert (
        client.get(
            "/api/v1/organizations/00000000-0000-0000-0000-000000000000",
            headers=auth_headers(alice_tok),
        ).status_code
        == 404
    )


@pytest.mark.security
def test_multi_org_distinct_roles_and_revocation(client: TestClient) -> None:
    owner_a = register_and_login(client, email="owner@alpha.example.com")
    user_x = register_and_login(client, email="userx@shared.example.com")
    owner_a_tok = str(owner_a["access_token"])
    user_x_tok = str(user_x["access_token"])

    org_alpha = create_org(client, token=owner_a_tok, name="Alpha", slug="alpha-sec")
    org_alpha_id = str(org_alpha["id"])
    # user_x owns Org Beta, but is only a viewer in Org Alpha
    org_beta = create_org(client, token=user_x_tok, name="Beta", slug="beta-sec")
    org_beta_id = str(org_beta["id"])

    inv = client.post(
        f"/api/v1/organizations/{org_alpha_id}/invitations",
        headers=auth_headers(owner_a_tok),
        json={"email": "userx@shared.example.com", "role": "viewer"},
    ).json()
    acc = client.post(
        "/api/v1/invitations/accept",
        headers=auth_headers(user_x_tok),
        json={"token": inv["invitation_token"]},
    ).json()
    user_x_alpha_membership_id = str(acc["id"])

    # Owner in Beta can update Beta, but viewer in Alpha cannot update Alpha or self-promote
    assert (
        client.patch(
            f"/api/v1/organizations/{org_beta_id}",
            headers=auth_headers(user_x_tok),
            json={"name": "Beta Updated"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/organizations/{org_alpha_id}",
            headers=auth_headers(user_x_tok),
            json={"name": "Unauthorized"},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/v1/organizations/{org_alpha_id}/members/{user_x_alpha_membership_id}/role",
            headers=auth_headers(user_x_tok),
            json={"role": "owner"},
        ).status_code
        == 403
    )

    # Owner revokes user_x's membership in Alpha; subsequent access must fail closed
    rev = client.post(
        f"/api/v1/organizations/{org_alpha_id}/members/{user_x_alpha_membership_id}/revoke",
        headers=auth_headers(owner_a_tok),
    )
    assert rev.status_code == 200
    assert (
        client.get(
            f"/api/v1/organizations/{org_alpha_id}",
            headers=auth_headers(user_x_tok),
        ).status_code
        == 403
    )


@pytest.mark.security
def test_tenant_scope_restores_context_even_on_exception() -> None:
    assert get_current_org_id() is None
    with tenant_scope("org-outer"):
        assert get_current_org_id() == "org-outer"
        with pytest.raises(RuntimeError, match="boom"), tenant_scope("org-inner"):
            assert get_current_org_id() == "org-inner"
            raise RuntimeError("boom")
        assert get_current_org_id() == "org-outer"
    assert get_current_org_id() is None
