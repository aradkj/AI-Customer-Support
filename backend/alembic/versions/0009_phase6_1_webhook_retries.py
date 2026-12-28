"""Phase 6.1 webhook retry metadata and encrypted-at-rest outbound secret envelope.

Revision ID: 0009_phase6_1_webhook_retries
Revises: 0008_phase6_integrations_events
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009_phase6_1_webhook_retries"
down_revision: str | None = "0008_phase6_integrations_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "integration_instances",
        sa.Column("signing_secret_encrypted", sa.Text(), nullable=True),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "webhook_deliveries",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("webhook_deliveries", "updated_at")
    op.drop_column("webhook_deliveries", "delivered_at")
    op.drop_column("webhook_deliveries", "next_retry_at")
    op.drop_column("webhook_deliveries", "max_attempts")
    op.drop_column("integration_instances", "signing_secret_encrypted")
