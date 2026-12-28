"""Order each note's chunks by position for representative and sibling lookups."""

from collections.abc import Sequence

from alembic import op

revision = "202612281520_chunk_order"
down_revision = "202612281130_slim_edges_pairing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_obsidian_chunks_note_id"
_TABLE = "obsidian_chunks"


def upgrade() -> None:
    """Replace the secondary UUID key. The primary key still indexes chunk IDs."""
    op.drop_index(_INDEX, table_name=_TABLE)
    op.create_index(_INDEX, _TABLE, ["note_id", "chunk_index"])


def downgrade() -> None:
    """Restore the older note and chunk-ID ordering."""
    op.drop_index(_INDEX, table_name=_TABLE)
    op.create_index(_INDEX, _TABLE, ["note_id", "id"])
