"""Phase 6.2.2 durable fair round-robin webhook discovery cursor & bounded p_limit.

Replaces the first-page-only ``ORDER BY organization_id LIMIT ...`` discovery RPC with a
concurrency-safe durable round-robin cursor stored in ``public.webhook_scheduler_state``.
Uses ``FOR UPDATE`` on the singleton cursor row so concurrent worker replicas advance the
cursor fairly with wraparound and never starve organizations beyond the first page.

Revision ID: 0012_phase6_2_2_fair_scheduler
Revises: 0011_phase6_2_1_worker_discovery
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012_phase6_2_2_fair_scheduler"
down_revision: str | None = "0011_phase6_2_1_worker_discovery"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "webhook_scheduler_state",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("last_org_id", sa.String(length=36), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(
        "INSERT INTO webhook_scheduler_state (id, last_org_id, updated_at) "
        "VALUES ('default', NULL, CURRENT_TIMESTAMP)"
    )

    if bind.dialect.name != "postgresql":
        return

    # Lock down scheduler control-plane table from ordinary roles.
    op.execute("REVOKE ALL ON TABLE public.webhook_scheduler_state FROM PUBLIC;")

    # Replace discovery RPC with durable round-robin cursor + wraparound + strict NULL-safe limit.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.webhook_worker_discover_due_orgs(
            p_now timestamptz,
            p_limit integer DEFAULT 100
        )
        RETURNS TABLE (organization_id varchar(36))
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
        DECLARE
            v_limit integer;
            v_cursor varchar(36);
            v_count integer := 0;
            v_last varchar(36);
            v_out varchar(36)[] := ARRAY[]::varchar(36)[];
            v_row record;
        BEGIN
            -- Strict NULL-safe clamp: never allow NULL/negative/huge values to run unbounded.
            v_limit := LEAST(GREATEST(COALESCE(p_limit, 100), 1), 500);

            SELECT s.last_org_id
            INTO v_cursor
            FROM public.webhook_scheduler_state s
            WHERE s.id = 'default'
            FOR UPDATE;

            -- First pass: organizations strictly after the durable cursor.
            FOR v_row IN
                SELECT DISTINCT d.organization_id
                FROM public.webhook_deliveries d
                WHERE (
                    (
                        d.status IN ('pending', 'failed')
                        AND d.terminal_failure = false
                        AND d.attempts < d.max_attempts
                        AND (d.next_retry_at IS NULL OR d.next_retry_at <= p_now)
                    )
                    OR (
                        d.status = 'processing'
                        AND d.lease_expires_at IS NOT NULL
                        AND d.lease_expires_at < p_now
                    )
                )
                AND (v_cursor IS NULL OR d.organization_id > v_cursor)
                ORDER BY d.organization_id ASC
                LIMIT v_limit
            LOOP
                v_out := array_append(v_out, v_row.organization_id);
                v_last := v_row.organization_id;
                v_count := v_count + 1;
            END LOOP;

            -- Wraparound pass: if page not full and cursor was set, scan from start up to cursor.
            IF v_count < v_limit AND v_cursor IS NOT NULL THEN
                FOR v_row IN
                    SELECT DISTINCT d.organization_id
                    FROM public.webhook_deliveries d
                    WHERE (
                        (
                            d.status IN ('pending', 'failed')
                            AND d.terminal_failure = false
                            AND d.attempts < d.max_attempts
                            AND (d.next_retry_at IS NULL OR d.next_retry_at <= p_now)
                        )
                        OR (
                            d.status = 'processing'
                            AND d.lease_expires_at IS NOT NULL
                            AND d.lease_expires_at < p_now
                        )
                    )
                    AND d.organization_id <= v_cursor
                    ORDER BY d.organization_id ASC
                    LIMIT (v_limit - v_count)
                LOOP
                    v_out := array_append(v_out, v_row.organization_id);
                    v_last := v_row.organization_id;
                    v_count := v_count + 1;
                END LOOP;
            END IF;

            IF v_count > 0 THEN
                UPDATE public.webhook_scheduler_state
                SET last_org_id = v_last,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = 'default';
            ELSE
                UPDATE public.webhook_scheduler_state
                SET last_org_id = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = 'default';
            END IF;

            RETURN QUERY SELECT unnest(v_out);
        END;
        $$;
        """
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer) "
        "FROM PUBLIC;"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            """
            CREATE OR REPLACE FUNCTION public.webhook_worker_discover_due_orgs(
                p_now timestamptz,
                p_limit integer DEFAULT 100
            )
            RETURNS TABLE (organization_id varchar(36))
            LANGUAGE sql
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT DISTINCT d.organization_id
                FROM public.webhook_deliveries d
                WHERE (
                    (
                        d.status IN ('pending', 'failed')
                        AND d.terminal_failure = false
                        AND d.attempts < d.max_attempts
                        AND (d.next_retry_at IS NULL OR d.next_retry_at <= p_now)
                    )
                    OR (
                        d.status = 'processing'
                        AND d.lease_expires_at IS NOT NULL
                        AND d.lease_expires_at < p_now
                    )
                )
                ORDER BY d.organization_id
                LIMIT GREATEST(1, LEAST(COALESCE(p_limit, 100), 500));
            $$;
            """
        )
        op.execute(
            "REVOKE ALL ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer) "
            "FROM PUBLIC;"
        )

    op.drop_table("webhook_scheduler_state")
