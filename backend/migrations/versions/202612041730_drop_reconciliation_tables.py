"""Drop the retired memory reconciliation and temporal overlay tables.

Canonical Context temporal metadata and supersede relationships live in
Obsidian-managed Markdown frontmatter and indexed graph edges; the five SQL
reconciliation/temporal tables have no remaining runtime reader or writer.
PostgreSQL removes each table's indexes and constraints with the table.

Revision ID: 202612041730_drop_reconcile
Revises: 202612021200_drop_sql_context
Create Date: 2026-12-04 17:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "202612041730_drop_reconcile"
down_revision: str | None = "202612021200_drop_sql_context"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop reconciliation and temporal overlay tables children first."""
    op.drop_table("memory_reconciliation_results")
    op.drop_table("memory_reconciliation_plans")
    op.drop_table("memory_relations")
    op.drop_table("memory_conflict_sets")
    op.drop_table("context_temporal_states")


def downgrade() -> None:
    """Leave the destructive reconciliation table retirement in place."""
