"""Integration tests for SQL-aggregated analytics overview & tenant-scoped SSE events."""

import pytest
from fastapi.testclient import TestClient

from app.modules.events.bus import org_event_bus
from tests.conftest import auth_headers, create_org, register_and_login


@pytest.mark.integration
def test_analytics_overview_and_tenant_scoped_sse_stream(client: TestClient) -> None:
    oa = register_and_login(client, email="an-oa@example.com")
    tok_a = str(oa["access_token"])
    org_a = create_org(client, token=tok_a, name="Analytics A", slug="analytics-a")
    org_a_id = str(org_a["id"])

    ob = register_and_login(client, email="an-ob@example.com")
    tok_b = str(ob["access_token"])
    org_b = create_org(client, token=tok_b, name="Analytics B", slug="analytics-b")
    org_b_id = str(org_b["id"])

    # Create a real ticket in Org A
    client.post(
        f"/api/v1/organizations/{org_a_id}/tickets",
        headers=auth_headers(tok_a),
        json={"subject": "Dashboard check", "description": "Count me", "priority": "high"},
    )

    ov_a = client.get(
        f"/api/v1/organizations/{org_a_id}/analytics/overview",
        headers=auth_headers(tok_a),
    )
    assert ov_a.status_code == 200
    data_a = ov_a.json()
    assert data_a["total_tickets"] == 1
    assert data_a["open_unresolved_tickets"] == 1
    assert data_a["tickets_by_priority"]["high"] == 1

    # Org B sees zero tickets
    ov_b = client.get(
        f"/api/v1/organizations/{org_b_id}/analytics/overview",
        headers=auth_headers(tok_b),
    )
    assert ov_b.status_code == 200
    assert ov_b.json()["total_tickets"] == 0

    # Cross-tenant SSE cannot see Org A events
    org_event_bus.publish(
        organization_id=org_a_id,
        event_type="ticket.created",
        payload={"ticket_number": "SUP-SECRET-A"},
        is_internal_only=False,
    )
    sse_a = client.get(
        f"/api/v1/organizations/{org_a_id}/events/stream?once=true",
        headers=auth_headers(tok_a),
    )
    assert sse_a.status_code == 200
    assert "SUP-SECRET-A" in sse_a.text

    sse_b = client.get(
        f"/api/v1/organizations/{org_b_id}/events/stream?once=true",
        headers=auth_headers(tok_b),
    )
    assert sse_b.status_code == 200
    assert "SUP-SECRET-A" not in sse_b.text
