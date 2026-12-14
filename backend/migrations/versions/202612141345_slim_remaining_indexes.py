"""Drop remaining zero-scan and duplicate Obsidian B-tree indexes.

Drops ``ix_obsidian_edges_target_path`` (zero scans; no SQL query filters on
``target_path``), ``ix_obsidian_files_project`` (covered by composite recall
index ``ix_obsidian_files_recall_scope``), and
``ix_obsidian_files_index_status`` (duplicate leading prefix of
``ix_obsidian_files_recall_scope``).

Revision ID: 202612141345_slim_idx
Revises: 202612141230_slim_chunks
Create Date: 2026-12-14 13:45:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "202612141345_slim_idx"
down_revision: str | None = "202612141230_slim_chunks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop zero-scan and duplicate single-column B-tree indexes."""
    op.execute("DROP INDEX IF EXISTS ix_obsidian_edges_target_path")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_project")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_index_status")


def downgrade() -> None:
    """Recreate the three dropped single-column B-tree indexes."""
    op.create_index(
        "ix_obsidian_files_index_status",
        "obsidian_files",
        ["index_status"],
        unique=False,
    )
    op.create_index(
        "ix_obsidian_files_project",
        "obsidian_files",
        ["project"],
        unique=False,
    )
    op.create_index(
        "ix_obsidian_edges_target_path",
        "obsidian_edges",
        ["target_path"],
        unique=False,
    )
