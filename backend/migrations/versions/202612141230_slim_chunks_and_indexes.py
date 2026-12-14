"""Drop redundant Obsidian chunk embedding metadata columns and unused indexes.

1. Backfills ``obsidian_chunks.embedding_fingerprint_key`` via SQL
   ``json_build_object(...)`` for any legacy embedded chunk where
   ``embedding IS NOT NULL AND embedding_fingerprint_key IS NULL``.
2. Drops extended statistics ``st_obsidian_chunks_embedding_meta``, composite
   index ``ix_obsidian_chunks_embedding_model_dimensions``, and the six
   redundant per-chunk metadata columns (``embedding_model``,
   ``embedding_dimensions``, ``embedding_provider``,
   ``embedding_provider_version``, ``embedding_pooling_mode``,
   ``embedding_normalize``), retaining ``embedding_fingerprint_key`` as the
   single canonical fingerprint authority.
3. Drops zero-scan / duplicate B-tree indexes on ``obsidian_files``
   (``ix_obsidian_files_relative_path``, ``ix_obsidian_files_alexandria_type``,
   ``ix_obsidian_files_status``, ``ix_obsidian_files_content_hash``) and
   ``obsidian_edges`` (``ix_obsidian_edges_relation``,
   ``ix_obsidian_edges_source_kind``).

Revision ID: 202612141230_slim_chunks
Revises: 202612140030_pg_maint_jobs
Create Date: 2026-12-14 12:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "202612141230_slim_chunks"
down_revision: str | None = "202612140030_pg_maint_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Backfill missing chunk fingerprint keys, drop redundant columns, and drop unused indexes."""
    op.execute(
        """
        UPDATE obsidian_chunks
        SET embedding_fingerprint_key = json_build_object(
            'dimensions', embedding_dimensions,
            'model', embedding_model,
            'normalize', embedding_normalize,
            'pooling_mode', embedding_pooling_mode,
            'provider', embedding_provider,
            'provider_version', embedding_provider_version
        )::text
        WHERE embedding IS NOT NULL
          AND embedding_fingerprint_key IS NULL
        """
    )

    op.execute("DROP STATISTICS IF EXISTS st_obsidian_chunks_embedding_meta")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_chunks_embedding_model_dimensions")

    op.drop_column("obsidian_chunks", "embedding_normalize")
    op.drop_column("obsidian_chunks", "embedding_pooling_mode")
    op.drop_column("obsidian_chunks", "embedding_provider_version")
    op.drop_column("obsidian_chunks", "embedding_provider")
    op.drop_column("obsidian_chunks", "embedding_dimensions")
    op.drop_column("obsidian_chunks", "embedding_model")

    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_relative_path")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_alexandria_type")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_status")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_content_hash")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_edges_relation")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_edges_source_kind")
    op.execute("DROP TABLE IF EXISTS context_projection_integrity_snapshot")


def downgrade() -> None:
    """Recreate chunk embedding metadata columns, backfill from JSON keys, and restore indexes."""
    op.add_column(
        "obsidian_chunks",
        sa.Column("embedding_model", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "obsidian_chunks",
        sa.Column("embedding_dimensions", sa.Integer(), nullable=True),
    )
    op.add_column(
        "obsidian_chunks",
        sa.Column("embedding_provider", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "obsidian_chunks",
        sa.Column("embedding_provider_version", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "obsidian_chunks",
        sa.Column("embedding_pooling_mode", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "obsidian_chunks",
        sa.Column("embedding_normalize", sa.Boolean(), nullable=True),
    )

    op.execute(
        """
        UPDATE obsidian_chunks AS chunks
        SET
            embedding_model = CASE
                WHEN jsonb_typeof(fp.payload -> 'model') = 'string'
                THEN fp.payload ->> 'model'
            END,
            embedding_dimensions = CASE
                WHEN jsonb_typeof(fp.payload -> 'dimensions') = 'number'
                 AND pg_input_is_valid(fp.payload ->> 'dimensions', 'integer')
                THEN (fp.payload ->> 'dimensions')::integer
            END,
            embedding_provider = CASE
                WHEN jsonb_typeof(fp.payload -> 'provider') = 'string'
                THEN fp.payload ->> 'provider'
            END,
            embedding_provider_version = CASE
                WHEN jsonb_typeof(fp.payload -> 'provider_version') = 'string'
                THEN fp.payload ->> 'provider_version'
            END,
            embedding_pooling_mode = CASE
                WHEN jsonb_typeof(fp.payload -> 'pooling_mode') = 'string'
                THEN fp.payload ->> 'pooling_mode'
            END,
            embedding_normalize = CASE
                WHEN jsonb_typeof(fp.payload -> 'normalize') = 'boolean'
                THEN (fp.payload ->> 'normalize')::boolean
            END
        FROM (
            SELECT
                id,
                CASE
                    WHEN pg_input_is_valid(embedding_fingerprint_key, 'jsonb')
                    THEN embedding_fingerprint_key::jsonb
                END AS payload
            FROM obsidian_chunks
            WHERE embedding_fingerprint_key IS NOT NULL
        ) AS fp
        WHERE chunks.id = fp.id
          AND fp.payload IS NOT NULL
          AND jsonb_typeof(fp.payload) = 'object'
        """
    )

    op.create_index(
        "ix_obsidian_chunks_embedding_model_dimensions",
        "obsidian_chunks",
        ["embedding_model", "embedding_dimensions"],
        unique=False,
    )
    op.execute(
        "CREATE STATISTICS IF NOT EXISTS st_obsidian_chunks_embedding_meta "
        "(dependencies, mcv) ON embedding_model, embedding_dimensions, "
        "embedding_fingerprint_key FROM obsidian_chunks"
    )
    op.create_index(
        "ix_obsidian_files_relative_path",
        "obsidian_files",
        ["relative_path"],
        unique=False,
    )
    op.create_index(
        "ix_obsidian_files_alexandria_type",
        "obsidian_files",
        ["alexandria_type"],
        unique=False,
    )
    op.create_index(
        "ix_obsidian_files_status",
        "obsidian_files",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_obsidian_files_content_hash",
        "obsidian_files",
        ["content_hash"],
        unique=False,
    )
    op.create_index(
        "ix_obsidian_edges_relation",
        "obsidian_edges",
        ["relation"],
        unique=False,
    )
    op.create_index(
        "ix_obsidian_edges_source_kind",
        "obsidian_edges",
        ["source_kind"],
        unique=False,
    )
    op.create_table(
        "context_projection_integrity_snapshot",
        sa.Column("singleton_id", sa.Integer(), nullable=False),
        sa.Column("source_revision", sa.String(length=255), nullable=False),
        sa.Column("scanned_count", sa.Integer(), nullable=False),
        sa.Column("valid_count", sa.Integer(), nullable=False),
        sa.Column("invalid_count", sa.Integer(), nullable=False),
        sa.Column("failure_counts", sa.JSON(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "singleton_id = 1",
            name="ck_context_projection_integrity_singleton",
        ),
        sa.CheckConstraint(
            "scanned_count >= 0 AND valid_count >= 0 AND invalid_count >= 0",
            name="ck_context_projection_integrity_non_negative_counts",
        ),
        sa.CheckConstraint(
            "valid_count + invalid_count = scanned_count",
            name="ck_context_projection_integrity_count_balance",
        ),
        sa.PrimaryKeyConstraint("singleton_id"),
    )
