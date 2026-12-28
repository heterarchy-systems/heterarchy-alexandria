"""Keep one source timestamp and only the lookup key for the singleton pairing code."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "202612281130_slim_edges_pairing"
down_revision = "202612280400_pending_order"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PAIRING = "mcp_oauth_pairing_codes"


def upgrade() -> None:
    """Reject independent edge timestamps before removing the redundant column."""
    op.execute("LOCK TABLE obsidian_files IN SHARE MODE")
    op.execute("LOCK TABLE obsidian_edges IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM obsidian_edges e
                JOIN obsidian_files f ON f.note_id = e.source_note_id
                WHERE e.indexed_at IS DISTINCT FROM f.indexed_at
            ) THEN
                RAISE EXCEPTION 'Independent edge timestamps require review';
            END IF;
        END $$
    """)
    op.drop_column("obsidian_edges", "indexed_at")
    for column in ("expires_at", "consumed_at"):
        op.drop_index(f"ix_{_PAIRING}_{column}", table_name=_PAIRING)


def downgrade() -> None:
    """Reconstruct the timestamp from the source row protected by the foreign key."""
    op.add_column("obsidian_edges", sa.Column("indexed_at", sa.DateTime(timezone=True)))
    op.execute("""
        UPDATE obsidian_edges e SET indexed_at = f.indexed_at
        FROM obsidian_files f WHERE f.note_id = e.source_note_id
    """)
    op.alter_column("obsidian_edges", "indexed_at", nullable=False)
    for column in ("expires_at", "consumed_at"):
        op.create_index(f"ix_{_PAIRING}_{column}", _PAIRING, [column])
