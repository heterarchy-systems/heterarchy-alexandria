"""Retain verified prior editions while their shared canonical source exists."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "202612261200_editions"
down_revision: str | None = "202612141700_ops_fp_idx"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Start collecting dated revisions prospectively, without estimating missing history."""
    op.add_column(
        "obsidian_files", sa.Column("revision_seen_at", sa.DateTime(timezone=True))
    )
    op.create_index(
        "ix_context_content_owner",
        "obsidian_files",
        ["content_hash", "recall_scope", "recall_project"],
    )
    op.create_index("ix_obsidian_files_title", "obsidian_files", ["title"])
    # Equality lookups on free-form metadata must also admit long foreign values.
    for name, expression in (
        ("date", "(frontmatter_json ->> 'date')"),
        ("week", "(frontmatter_json ->> 'week')"),
        ("entity", "btrim(frontmatter_json ->> 'entity')"),
    ):
        op.create_index(
            f"ix_obsidian_files_{name}",
            "obsidian_files",
            [sa.text(expression)],
            postgresql_using="hash",
        )
    op.create_table(
        "obsidian_context_revisions",
        sa.Column(
            "note_id",
            sa.String(255),
            sa.ForeignKey("obsidian_files.note_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("seen_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("snapshot", sa.Text(), nullable=False),
        sa.CheckConstraint("seen_at < replaced_at", name="ck_context_revision_window"),
    )


def downgrade() -> None:
    """Dropping this version also drops retained evidence. Export it before rollback."""
    op.drop_table("obsidian_context_revisions")
    for name in ("entity", "week", "date", "title"):
        op.drop_index(f"ix_obsidian_files_{name}", table_name="obsidian_files")
    op.drop_index("ix_context_content_owner", table_name="obsidian_files")
    op.drop_column("obsidian_files", "revision_seen_at")
