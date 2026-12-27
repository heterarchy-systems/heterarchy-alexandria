"""Index nonempty chunks that still need an embedding or its fingerprint."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "202612280300_pending_embeddings"
down_revision = "202612270100_recall_fields"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Build a partial index without changing stored vectors."""
    op.create_index(
        "ix_obsidian_chunks_pending",
        "obsidian_chunks",
        ["note_id"],
        postgresql_where=sa.text(
            "token_count > 0 AND (embedding IS NULL OR embedding_fingerprint_key IS NULL)"
        ),
    )


def downgrade() -> None:
    """Remove only the derived index."""
    op.drop_index("ix_obsidian_chunks_pending", table_name="obsidian_chunks")
