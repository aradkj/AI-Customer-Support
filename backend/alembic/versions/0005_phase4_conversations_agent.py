"""Phase 4 conversations, conversation messages, and agent executions with PostgreSQL RLS.

Revision ID: 0005_phase4_conversations_agent
Revises: 0004_phase3_providers_usage
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_phase4_conversations_agent"
down_revision: str | None = "0004_phase3_providers_usage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_TABLES = (
    "conversations",
    "conversation_messages",
    "agent_executions",
)


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("owner_user_id", sa.String(length=36), nullable=True),
        sa.Column("collection_id", sa.String(length=36), nullable=True),
        sa.Column("subject", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="en"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="open"),
        sa.Column("handoff_recommended", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("handoff_reason", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'handoff_requested', 'closed')",
            name="ck_conversations_status",
        ),
        sa.ForeignKeyConstraint(
            ["collection_id"], ["knowledge_collections.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_conversations_organization_id", "conversations", ["organization_id"])
    op.create_index("ix_conversations_owner_user_id", "conversations", ["owner_user_id"])
    op.create_index("ix_conversations_status", "conversations", ["status"])
    op.create_index(
        "ix_conversations_org_owner", "conversations", ["organization_id", "owner_user_id"]
    )

    op.create_table(
        "conversation_messages",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="customer"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("is_internal", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("language", sa.String(length=16), nullable=True),
        sa.Column("citations_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role IN ('customer', 'assistant', 'internal_note', 'system')",
            name="ck_conv_messages_role",
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_conversation_messages_organization_id", "conversation_messages", ["organization_id"]
    )
    op.create_index(
        "ix_conversation_messages_conversation_id", "conversation_messages", ["conversation_id"]
    )
    op.create_index("ix_conversation_messages_created_at", "conversation_messages", ["created_at"])
    op.create_index(
        "ix_conv_messages_org_conv_created",
        "conversation_messages",
        ["organization_id", "conversation_id", "created_at"],
    )

    op.create_table(
        "agent_executions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("customer_message_id", sa.String(length=36), nullable=True),
        sa.Column("assistant_message_id", sa.String(length=36), nullable=True),
        sa.Column("request_id", sa.String(length=120), nullable=False, server_default="-"),
        sa.Column("outcome", sa.String(length=40), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="en"),
        sa.Column("intent", sa.String(length=64), nullable=False),
        sa.Column("intent_confidence", sa.Float(), nullable=False, server_default="0"),
        sa.Column("risk_decision", sa.String(length=40), nullable=False),
        sa.Column("data_classification", sa.String(length=32), nullable=True),
        sa.Column("evidence_outcome", sa.String(length=40), nullable=False),
        sa.Column(
            "prompt_injection_detected", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("handoff_recommended", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("handoff_reason", sa.Text(), nullable=True),
        sa.Column("abstention_reason", sa.Text(), nullable=True),
        sa.Column("provider_id", sa.String(length=64), nullable=True),
        sa.Column("model_id", sa.String(length=120), nullable=True),
        sa.Column("citations_json", sa.JSON(), nullable=False),
        sa.Column("diagnostics_json", sa.JSON(), nullable=False),
        sa.Column("total_latency_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("step_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["assistant_message_id"], ["conversation_messages.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["customer_message_id"], ["conversation_messages.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_agent_executions_organization_id", "agent_executions", ["organization_id"])
    op.create_index("ix_agent_executions_conversation_id", "agent_executions", ["conversation_id"])
    op.create_index("ix_agent_executions_outcome", "agent_executions", ["outcome"])
    op.create_index("ix_agent_executions_created_at", "agent_executions", ["created_at"])
    op.create_index(
        "ix_agent_exec_org_conv", "agent_executions", ["organization_id", "conversation_id"]
    )
    op.create_index("ix_agent_exec_org_outcome", "agent_executions", ["organization_id", "outcome"])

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

    op.drop_table("agent_executions")
    op.drop_table("conversation_messages")
    op.drop_table("conversations")
