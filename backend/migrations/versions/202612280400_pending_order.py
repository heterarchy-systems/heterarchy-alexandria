"""Order pending chunks by the same keys as the reindex batch."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "202612280400_pending_order"
down_revision = "202612280300_pending_embeddings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_obsidian_chunks_pending"
_PENDING = sa.text(
    "token_count > 0 AND (embedding IS NULL OR embedding_fingerprint_key IS NULL)"
)


def upgrade() -> None:
    """Cover queue order and the note visibility lookup."""
    op.drop_index(_INDEX, table_name="obsidian_chunks")
    op.create_index(
        _INDEX,
        "obsidian_chunks",
        [sa.text("embedding_indexed_at NULLS FIRST"), "created_at", "id"],
        postgresql_include=["note_id"],
        postgresql_where=_PENDING,
    )


def downgrade() -> None:
    """Restore the previous partial index."""
    op.drop_index(_INDEX, table_name="obsidian_chunks")
    op.create_index(_INDEX, "obsidian_chunks", ["note_id"], postgresql_where=_PENDING)
