"""Drop write-only context_change_log table.

The ``context_change_log`` table and ``GET /memory/contexts/retrieval/changes``
delta-sync endpoint had zero production or CLI/MCP readers following the Core-5
MCP cutover while incurring extra PostgreSQL write I/O on every Obsidian note
mutation and vault reindex.

Revision ID: 202612081200_drop_changelog
Revises: 202612071400_search_perf
Create Date: 2026-12-08 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "202612081200_drop_changelog"
down_revision: str | None = "202612071400_search_perf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop the retired write-only context_change_log table."""
    op.drop_table("context_change_log")


def downgrade() -> None:
    """Recreate the empty context_change_log table for downgrade round-trips."""
    op.create_table(
        "context_change_log",
        sa.Column(
            "sequence",
            sa.BigInteger(),
            sa.Identity(always=False),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("context_id", sa.String(length=255), nullable=False),
        sa.Column("change_kind", sa.String(length=16), nullable=False),
        sa.Column("content_hash", sa.LargeBinary(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "change_kind IN ('created', 'updated', 'archived', 'superseded', 'deleted')",
            name="ck_context_change_log_change_kind",
        ),
    )
    op.create_index(
        "ix_context_change_log_context_id",
        "context_change_log",
        ["context_id"],
        unique=False,
    )
