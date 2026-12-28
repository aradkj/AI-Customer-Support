"""Phase 6.2 durable webhook outbox payload, leases, terminal failure & due index.

Revision ID: 0010_phase6_2_durable_outbox
Revises: 0009_phase6_1_webhook_retries
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_phase6_2_durable_outbox"
down_revision: str | None = "0009_phase6_1_webhook_retries"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column(
        "webhook_deliveries",
        sa.Column("payload_json", sa.JSON(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("payload_version", sa.String(length=16), nullable=False, server_default="v1"),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("terminal_failure", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("lease_owner", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )

    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("webhook_deliveries") as batch_op:
            batch_op.drop_constraint("ck_webhook_deliveries_status", type_="check")
            batch_op.create_check_constraint(
                "ck_webhook_deliveries_status",
                "status IN ('pending', 'processing', 'delivered', 'failed', 'skipped')",
            )
    else:
        op.drop_constraint("ck_webhook_deliveries_status", "webhook_deliveries", type_="check")
        op.create_check_constraint(
            "ck_webhook_deliveries_status",
            "webhook_deliveries",
            "status IN ('pending', 'processing', 'delivered', 'failed', 'skipped')",
        )

    op.create_index(
        "ix_webhook_deliveries_due",
        "webhook_deliveries",
        ["status", "next_retry_at", "lease_expires_at"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_index("ix_webhook_deliveries_due", table_name="webhook_deliveries")

    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("webhook_deliveries") as batch_op:
            batch_op.drop_constraint("ck_webhook_deliveries_status", type_="check")
            batch_op.create_check_constraint(
                "ck_webhook_deliveries_status",
                "status IN ('pending', 'delivered', 'failed', 'skipped')",
            )
    else:
        op.drop_constraint("ck_webhook_deliveries_status", "webhook_deliveries", type_="check")
        op.create_check_constraint(
            "ck_webhook_deliveries_status",
            "webhook_deliveries",
            "status IN ('pending', 'delivered', 'failed', 'skipped')",
        )

    op.drop_column("webhook_deliveries", "last_attempt_at")
    op.drop_column("webhook_deliveries", "lease_expires_at")
    op.drop_column("webhook_deliveries", "lease_owner")
    op.drop_column("webhook_deliveries", "terminal_failure")
    op.drop_column("webhook_deliveries", "payload_version")
    op.drop_column("webhook_deliveries", "payload_json")
