"""Phase 5 ticketing, assignment history, escalations, and AI handoff with PostgreSQL RLS.

Revision ID: 0006_phase5_ticketing_handoff
Revises: 0005_phase4_conversations_agent
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_phase5_ticketing_handoff"
down_revision: str | None = "0005_phase4_conversations_agent"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_TABLES = (
    "tickets",
    "ticket_messages",
    "ticket_assignment_history",
    "ticket_escalations",
)


def upgrade() -> None:
    op.create_table(
        "tickets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("ticket_number", sa.String(length=32), nullable=False),
        sa.Column("customer_user_id", sa.String(length=36), nullable=True),
        sa.Column("conversation_id", sa.String(length=36), nullable=True),
        sa.Column("active_conversation_lock", sa.String(length=36), nullable=True),
        sa.Column("agent_execution_id", sa.String(length=36), nullable=True),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="open"),
        sa.Column("priority", sa.String(length=16), nullable=False, server_default="normal"),
        sa.Column("category", sa.String(length=64), nullable=False, server_default="general"),
        sa.Column("source", sa.String(length=24), nullable=False, server_default="customer"),
        sa.Column("handoff_reason", sa.String(length=64), nullable=True),
        sa.Column("handoff_summary", sa.Text(), nullable=True),
        sa.Column("evidence_refs_json", sa.JSON(), nullable=False),
        sa.Column("assigned_to_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("last_modified_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("reopen_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("first_assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'assigned', 'in_progress', 'waiting_for_customer', "
            "'waiting_for_internal_review', 'resolved', 'closed')",
            name="ck_tickets_status",
        ),
        sa.CheckConstraint(
            "priority IN ('low', 'normal', 'high', 'urgent')",
            name="ck_tickets_priority",
        ),
        sa.CheckConstraint(
            "source IN ('customer', 'ai_handoff', 'operator', 'api')",
            name="ck_tickets_source",
        ),
        sa.CheckConstraint("version >= 1", name="ck_tickets_version_positive"),
        sa.ForeignKeyConstraint(
            ["agent_execution_id"], ["agent_executions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["assigned_to_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["customer_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["last_modified_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "ticket_number", name="uq_tickets_org_number"),
        sa.UniqueConstraint(
            "organization_id",
            "active_conversation_lock",
            name="uq_tickets_org_active_conversation",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "agent_execution_id",
            name="uq_tickets_org_agent_execution",
        ),
    )
    op.create_index("ix_tickets_organization_id", "tickets", ["organization_id"])
    op.create_index("ix_tickets_customer_user_id", "tickets", ["customer_user_id"])
    op.create_index("ix_tickets_conversation_id", "tickets", ["conversation_id"])
    op.create_index("ix_tickets_agent_execution_id", "tickets", ["agent_execution_id"])
    op.create_index("ix_tickets_status", "tickets", ["status"])
    op.create_index("ix_tickets_priority", "tickets", ["priority"])
    op.create_index("ix_tickets_category", "tickets", ["category"])
    op.create_index("ix_tickets_source", "tickets", ["source"])
    op.create_index("ix_tickets_assigned_to_user_id", "tickets", ["assigned_to_user_id"])
    op.create_index("ix_tickets_created_at", "tickets", ["created_at"])
    op.create_index(
        "ix_tickets_org_status_priority", "tickets", ["organization_id", "status", "priority"]
    )
    op.create_index(
        "ix_tickets_org_assignee", "tickets", ["organization_id", "assigned_to_user_id"]
    )
    op.create_index("ix_tickets_org_customer", "tickets", ["organization_id", "customer_user_id"])

    op.create_table(
        "ticket_messages",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("ticket_id", sa.String(length=36), nullable=False),
        sa.Column("author_user_id", sa.String(length=36), nullable=True),
        sa.Column(
            "message_type", sa.String(length=32), nullable=False, server_default="customer_reply"
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("is_internal", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("conversation_message_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "message_type IN ('customer_reply', 'operator_reply', 'internal_note', 'system_event')",
            name="ck_ticket_messages_type",
        ),
        sa.CheckConstraint(
            "message_type != 'internal_note' OR is_internal = TRUE",
            name="ck_ticket_messages_internal_flag",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_message_id"], ["conversation_messages.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["author_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ticket_id"], ["tickets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ticket_messages_organization_id", "ticket_messages", ["organization_id"])
    op.create_index("ix_ticket_messages_ticket_id", "ticket_messages", ["ticket_id"])
    op.create_index("ix_ticket_messages_created_at", "ticket_messages", ["created_at"])
    op.create_index(
        "ix_ticket_messages_org_ticket_created",
        "ticket_messages",
        ["organization_id", "ticket_id", "created_at"],
    )

    op.create_table(
        "ticket_assignment_history",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("ticket_id", sa.String(length=36), nullable=False),
        sa.Column("previous_assignee_id", sa.String(length=36), nullable=True),
        sa.Column("new_assignee_id", sa.String(length=36), nullable=True),
        sa.Column("assigned_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["assigned_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["new_assignee_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["previous_assignee_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["ticket_id"], ["tickets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ticket_assignment_history_organization_id",
        "ticket_assignment_history",
        ["organization_id"],
    )
    op.create_index(
        "ix_ticket_assignment_history_ticket_id", "ticket_assignment_history", ["ticket_id"]
    )
    op.create_index(
        "ix_ticket_assignment_history_created_at", "ticket_assignment_history", ["created_at"]
    )
    op.create_index(
        "ix_ticket_assign_hist_org_ticket",
        "ticket_assignment_history",
        ["organization_id", "ticket_id", "created_at"],
    )

    op.create_table(
        "ticket_escalations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("ticket_id", sa.String(length=36), nullable=False),
        sa.Column("escalated_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("previous_priority", sa.String(length=16), nullable=False),
        sa.Column("new_priority", sa.String(length=16), nullable=False),
        sa.Column("previous_assignee_id", sa.String(length=36), nullable=True),
        sa.Column("new_assignee_id", sa.String(length=36), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["escalated_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["new_assignee_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["previous_assignee_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["ticket_id"], ["tickets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "ticket_id",
            "idempotency_key",
            name="uq_ticket_escalations_idempotency",
        ),
    )
    op.create_index(
        "ix_ticket_escalations_organization_id", "ticket_escalations", ["organization_id"]
    )
    op.create_index("ix_ticket_escalations_ticket_id", "ticket_escalations", ["ticket_id"])
    op.create_index("ix_ticket_escalations_created_at", "ticket_escalations", ["created_at"])
    op.create_index(
        "ix_ticket_escalations_org_ticket",
        "ticket_escalations",
        ["organization_id", "ticket_id", "created_at"],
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

    op.drop_table("ticket_escalations")
    op.drop_table("ticket_assignment_history")
    op.drop_table("ticket_messages")
    op.drop_table("tickets")
