"""Delete non-recallable _Ops chunk rows and replace chunk fingerprint index with partial index.

1. Deletes existing ``obsidian_chunks`` rows belonging to operational notes under
   vault-root ``_Ops/...`` or ``<alexandria_root>/_Ops/...`` while retaining
   ``obsidian_files`` and ``obsidian_edges`` rows.
2. Replaces full B-tree index ``ix_obsidian_chunks_embedding_fingerprint_key``
   with partial index ``ix_obsidian_chunks_active_fp_key`` filtered on
   ``token_count > 0``.

Revision ID: 202612141700_ops_fp_idx
Revises: 202612141345_slim_idx
Create Date: 2026-12-14 17:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "202612141700_ops_fp_idx"
down_revision: str | None = "202612141345_slim_idx"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Purge _Ops chunk rows and switch chunk fingerprint index to partial active-chunk index."""
    op.execute(
        r"""
        DELETE FROM obsidian_chunks
        USING obsidian_files
        WHERE obsidian_chunks.note_id = obsidian_files.note_id
          AND (
              obsidian_files.relative_path LIKE '\_Ops/%' ESCAPE '\'
              OR obsidian_files.relative_path LIKE '%/\_Ops/%' ESCAPE '\'
          )
        """
    )
    op.execute("DROP INDEX IF EXISTS ix_obsidian_chunks_embedding_fingerprint_key")
    op.create_index(
        "ix_obsidian_chunks_active_fp_key",
        "obsidian_chunks",
        ["embedding_fingerprint_key"],
        unique=False,
        postgresql_where=sa.text("token_count > 0"),
    )


def downgrade() -> None:
    """Restore full B-tree chunk fingerprint index."""
    op.execute("DROP INDEX IF EXISTS ix_obsidian_chunks_active_fp_key")
    op.create_index(
        "ix_obsidian_chunks_embedding_fingerprint_key",
        "obsidian_chunks",
        ["embedding_fingerprint_key"],
        unique=False,
    )
