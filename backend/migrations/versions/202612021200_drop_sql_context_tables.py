"""Drop the retired SQL Context lane tables.

Canonical Contexts live in Obsidian-backed storage; the SQL ``contexts`` table
and its chunk/access-event children have no remaining reader or writer.
PostgreSQL removes each table's own indexes (including the GIN full-text and
chunk lookup indexes), check constraints and foreign keys with the table. The
pgvector extension stays installed because ``obsidian_chunks`` still uses it.

Revision ID: 202612021200_drop_sql_context
Revises: 202610221200_context_id_255
Create Date: 2026-12-02 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "202612021200_drop_sql_context"
down_revision: str | None = "202610221200_context_id_255"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop SQL Context tables children first so foreign keys stay satisfied."""
    op.drop_table("context_access_events")
    op.drop_table("context_chunks")
    op.drop_table("contexts")


def downgrade() -> None:
    """Leave the destructive SQL Context cutover in place."""
