"""Phase 3 organization AI configs, usage events, and embedding reindex jobs with RLS.

Revision ID: 0004_phase3_providers_usage
Revises: 0003_phase2_documents_rag
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_phase3_providers_usage"
down_revision: str | None = "0003_phase2_documents_rag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_TABLES = (
    "organization_ai_configs",
    "ai_usage_events",
    "embedding_reindex_jobs",
)


def upgrade() -> None:
    op.create_table(
        "organization_ai_configs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column(
            "preferred_chat_provider", sa.String(length=64), nullable=False, server_default="ollama"
        ),
        sa.Column(
            "preferred_chat_model",
            sa.String(length=120),
            nullable=False,
            server_default="llama3.2",
        ),
        sa.Column(
            "preferred_embedding_provider",
            sa.String(length=64),
            nullable=False,
            server_default="ollama",
        ),
        sa.Column(
            "preferred_embedding_model",
            sa.String(length=120),
            nullable=False,
            server_default="nomic-embed-text",
        ),
        sa.Column(
            "preferred_embedding_dimensions", sa.Integer(), nullable=False, server_default="768"
        ),
        sa.Column("allowed_providers_json", sa.JSON(), nullable=False),
        sa.Column("allowed_models_json", sa.JSON(), nullable=False),
        sa.Column("prefer_local", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("fallback_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("max_latency_ms", sa.Integer(), nullable=True),
        sa.Column("daily_token_limit", sa.Integer(), nullable=True),
        sa.Column("updated_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", name="uq_org_ai_config_org_id"),
    )
    op.create_index(
        "ix_organization_ai_configs_organization_id",
        "organization_ai_configs",
        ["organization_id"],
        unique=True,
    )

    op.create_table(
        "ai_usage_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("provider_id", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=120), nullable=False),
        sa.Column("capability", sa.String(length=32), nullable=False),
        sa.Column("locality", sa.String(length=16), nullable=False),
        sa.Column("request_id", sa.String(length=120), nullable=False, server_default="-"),
        sa.Column("routing_decision_id", sa.String(length=36), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("embedding_input_count", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fallback_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("error_kind", sa.String(length=64), nullable=True),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ai_usage_events_organization_id", "ai_usage_events", ["organization_id"])
    op.create_index("ix_ai_usage_events_provider_id", "ai_usage_events", ["provider_id"])
    op.create_index("ix_ai_usage_events_model_id", "ai_usage_events", ["model_id"])
    op.create_index("ix_ai_usage_events_capability", "ai_usage_events", ["capability"])
    op.create_index(
        "ix_ai_usage_events_routing_decision_id", "ai_usage_events", ["routing_decision_id"]
    )
    op.create_index("ix_ai_usage_events_created_at", "ai_usage_events", ["created_at"])
    op.create_index("ix_ai_usage_org_created", "ai_usage_events", ["organization_id", "created_at"])
    op.create_index(
        "ix_ai_usage_org_provider_model",
        "ai_usage_events",
        ["organization_id", "provider_id", "model_id"],
    )

    op.create_table(
        "embedding_reindex_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("target_provider", sa.String(length=64), nullable=False),
        sa.Column("target_model", sa.String(length=120), nullable=False),
        sa.Column("target_dimensions", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("total_chunks", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("processed_chunks", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_chunks", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("requested_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')",
            name="ck_reindex_jobs_status",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_embedding_reindex_jobs_organization_id",
        "embedding_reindex_jobs",
        ["organization_id"],
    )
    op.create_index("ix_embedding_reindex_jobs_status", "embedding_reindex_jobs", ["status"])
    op.create_index(
        "ix_reindex_org_status", "embedding_reindex_jobs", ["organization_id", "status"]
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

    op.drop_table("embedding_reindex_jobs")
    op.drop_table("ai_usage_events")
    op.drop_table("organization_ai_configs")
