"""Phase 5.1 atomic per-organization ticket-number counter table with PostgreSQL FORCE RLS.

Revision ID: 0007_phase5_1_ticket_counters
Revises: 0006_phase5_ticketing_handoff
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_phase5_1_ticket_counters"
down_revision: str | None = "0006_phase5_ticketing_handoff"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ticket_counters",
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("next_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("next_number >= 1", name="ck_ticket_counters_positive"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("organization_id"),
    )

    # Backfill counters for any organizations with existing tickets so numbering continues cleanly.
    bind = op.get_bind()
    op.execute(
        sa.text(
            """
            INSERT INTO ticket_counters (organization_id, next_number, updated_at)
            SELECT organization_id, COUNT(*) + 1, CURRENT_TIMESTAMP
            FROM tickets
            GROUP BY organization_id
            """
        )
    )

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE ticket_counters ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE ticket_counters FORCE ROW LEVEL SECURITY")
        op.execute(
            """
            CREATE POLICY ticket_counters_tenant_isolation ON ticket_counters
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
        op.execute("DROP POLICY IF EXISTS ticket_counters_tenant_isolation ON ticket_counters")
        op.execute("ALTER TABLE ticket_counters NO FORCE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE ticket_counters DISABLE ROW LEVEL SECURITY")
    op.drop_table("ticket_counters")
