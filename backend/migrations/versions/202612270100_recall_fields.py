"""Project common recall predicates once when an indexed note changes."""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "202612270100_recall_fields"
down_revision: str | None = "202612261200_editions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Generate all columns in one table rewrite. Timestamp decoding stays at read time."""
    op.execute(
        """
        ALTER TABLE obsidian_files
          ADD COLUMN recall_created_at text GENERATED ALWAYS AS (
            nullif(frontmatter_json ->> 'created_at', '')
          ) STORED,
          ADD COLUMN recall_visibility text GENERATED ALWAYS AS (
            coalesce(upper(btrim(frontmatter_json ->> 'visibility')), 'GLOBAL')
          ) STORED NOT NULL,
          ADD COLUMN recall_is_daily boolean GENERATED ALWAYS AS (
            (frontmatter_json ->> 'compact_granularity') IS NOT DISTINCT FROM 'daily'
            OR (frontmatter_json ->> 'document_type') IS NOT DISTINCT FROM 'daily-temporal-compact'
          ) STORED NOT NULL
        """
    )


def downgrade() -> None:
    """Remove derived values only. Canonical frontmatter stays intact."""
    op.execute(
        """
        ALTER TABLE obsidian_files
          DROP COLUMN recall_is_daily,
          DROP COLUMN recall_visibility,
          DROP COLUMN recall_created_at
        """
    )
