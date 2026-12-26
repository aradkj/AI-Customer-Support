"""Baseline empty migration to verify Alembic migration plumbing.

Revision ID: 0001_initial_baseline
Revises:
Create Date: 2026-12-26
"""

from collections.abc import Sequence

revision: str = "0001_initial_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Baseline schema placeholder; Phase 1 adds core tenant and auth tables."""


def downgrade() -> None:
    """Rollback baseline placeholder."""
