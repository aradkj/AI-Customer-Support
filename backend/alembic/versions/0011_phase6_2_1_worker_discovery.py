"""Phase 6.2.1 minimal SECURITY DEFINER tenant-discovery RPC for least-privilege worker.

Returns ONLY ``organization_id`` values that have due pending/failed deliveries or expired
processing leases. Exposes ZERO payloads, ticket data, secrets, or integration configs.

Revision ID: 0011_phase6_2_1_worker_discovery
Revises: 0010_phase6_2_durable_outbox
Create Date: 2026-12-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011_phase6_2_1_worker_discovery"
down_revision: str | None = "0010_phase6_2_durable_outbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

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
            LIMIT GREATEST(1, LEAST(p_limit, 500));
        $$;
        """
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.webhook_worker_discover_due_orgs(timestamptz, integer) "
        "FROM PUBLIC;"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        "DROP FUNCTION IF EXISTS public.webhook_worker_discover_due_orgs(timestamptz, integer);"
    )
