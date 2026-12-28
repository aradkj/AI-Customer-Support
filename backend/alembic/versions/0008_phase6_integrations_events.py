"""Phase 6 business integrations, webhook deliveries & replay protection with PostgreSQL RLS.

Revision ID: 0008_phase6_integrations_events
Revises: 0007_phase5_1_ticket_counters
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_phase6_integrations_events"
down_revision: str | None = "0007_phase5_1_ticket_counters"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_TABLES = (
    "integration_instances",
    "webhook_deliveries",
    "webhook_replay_nonces",
)


def upgrade() -> None:
    op.create_table(
        "integration_instances",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("provider_type", sa.String(length=48), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("endpoint_url", sa.String(length=500), nullable=True),
        sa.Column("secret_hint", sa.String(length=16), nullable=True),
        sa.Column("signing_secret_digest", sa.String(length=128), nullable=True),
        sa.Column("subscribed_events_json", sa.JSON(), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column(
            "last_health_state", sa.String(length=24), nullable=False, server_default="unknown"
        ),
        sa.Column("last_error", sa.String(length=300), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "provider_type IN ('webhook', 'reference_echo')",
            name="ck_integrations_provider_type",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled', 'error')",
            name="ck_integrations_status",
        ),
        sa.CheckConstraint(
            "last_health_state IN ('healthy', 'degraded', 'unhealthy', 'unknown')",
            name="ck_integrations_health_state",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_integration_instances_organization_id", "integration_instances", ["organization_id"]
    )
    op.create_index(
        "ix_integrations_org_status", "integration_instances", ["organization_id", "status"]
    )

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("integration_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered', 'failed', 'skipped')",
            name="ck_webhook_deliveries_status",
        ),
        sa.ForeignKeyConstraint(
            ["integration_id"], ["integration_instances.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "integration_id",
            "idempotency_key",
            name="uq_webhook_deliveries_idempotency",
        ),
    )
    op.create_index(
        "ix_webhook_deliveries_organization_id", "webhook_deliveries", ["organization_id"]
    )
    op.create_index(
        "ix_webhook_deliveries_integration_id", "webhook_deliveries", ["integration_id"]
    )
    op.create_index("ix_webhook_deliveries_created_at", "webhook_deliveries", ["created_at"])
    op.create_index(
        "ix_webhook_deliveries_org_integration",
        "webhook_deliveries",
        ["organization_id", "integration_id", "created_at"],
    )

    op.create_table(
        "webhook_replay_nonces",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("integration_id", sa.String(length=36), nullable=False),
        sa.Column("nonce", sa.String(length=128), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["integration_id"], ["integration_instances.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "integration_id",
            "nonce",
            name="uq_webhook_replay_nonce",
        ),
    )
    op.create_index(
        "ix_webhook_replay_nonces_organization_id", "webhook_replay_nonces", ["organization_id"]
    )
    op.create_index(
        "ix_webhook_replay_nonces_integration_id", "webhook_replay_nonces", ["integration_id"]
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table in _RLS_TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"""
                CREATE POLICY {table}_tenant_isolation ON {table}
                USING (
                    current_setting('app.rls_bypass', true) = 'true'
                    OR organization_id = current_setting('app.current_org_id', true)
                )
                WITH CHECK (
                    current_setting('app.rls_bypass', true) = 'true'
                    OR organization_id = current_setting('app.current_org_id', true)
                )
                """
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table in _RLS_TABLES:
            op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
            op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.drop_table("webhook_replay_nonces")
    op.drop_table("webhook_deliveries")
    op.drop_table("integration_instances")
