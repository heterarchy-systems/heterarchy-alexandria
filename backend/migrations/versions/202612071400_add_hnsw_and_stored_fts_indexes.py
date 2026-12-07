"""Add pgvector HNSW index, stored FTS/recall columns, alias GIN, and stats.

1. Creates an ``IMMUTABLE`` ``obsidian_normalized_aliases(json)`` SQL helper and
   a ``GIN`` expression index ``ix_obsidian_files_normalized_aliases`` so exact
   scalar/array ``aliases`` and ``report_aliases`` lookups avoid full-table JSON
   scans and planner cardinality poisoning.
2. Adds stored ``search_document`` ``tsvector`` columns on ``obsidian_files`` and
   ``obsidian_chunks`` and converts ``ix_obsidian_files_search_document`` and
   ``ix_obsidian_chunks_search_document`` to direct ``GIN (search_document)``
   indexes so prefix rechecks and ``ts_rank_cd`` never decompress ``body``/``text``
   TOAST pages or re-tokenize strings at query time.
3. Adds stored ``recall_*`` generated columns on ``obsidian_files``, composite
   B-tree index ``ix_obsidian_files_recall_scope``, and extended multivariate
   statistics ``st_obsidian_files_recall_meta`` / ``st_obsidian_chunks_embedding_meta``
   so scoped vector/FTS recall avoids per-row JSON parsing and ``rows=1`` planner
   cardinality underestimation.
4. Widens ``ix_obsidian_chunks_note_id`` to ``(note_id, id)`` for index-only
   candidate chunk lookups and creates ``ix_obsidian_chunks_embedding_hnsw``
   (``USING hnsw (embedding vector_cosine_ops) WITH (m = 24, ef_construction = 128)``)
   single-threaded in memory for high-recall sub-10ms vector search.

Revision ID: 202612071400_search_perf
Revises: 202612061400_schema_cleanup
Create Date: 2026-12-07 14:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "202612071400_search_perf"
down_revision: str | None = "202612061400_schema_cleanup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OBSIDIAN_NORMALIZED_ALIASES_FUNCTION_SQL = r"""
CREATE OR REPLACE FUNCTION obsidian_normalized_aliases(frontmatter json)
RETURNS text[]
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT COALESCE(
        array_agg(DISTINCT regexp_replace(lower(btrim(raw_alias.val)), '\s+', ' ', 'g')),
        ARRAY[]::text[]
    )
    FROM (
        SELECT elem.value AS val
        FROM (
            VALUES
                (frontmatter::jsonb -> 'aliases'),
                (frontmatter::jsonb -> 'report_aliases')
        ) AS fields(field_val),
        LATERAL jsonb_array_elements_text(
            CASE
                WHEN jsonb_typeof(fields.field_val) = 'array' THEN fields.field_val
                ELSE '[]'::jsonb
            END
        ) AS elem(value)
        UNION ALL
        SELECT fields.scalar_val AS val
        FROM (
            VALUES
                (
                    CASE
                        WHEN jsonb_typeof(frontmatter::jsonb -> 'aliases') = 'string'
                        THEN frontmatter::jsonb ->> 'aliases'
                    END
                ),
                (
                    CASE
                        WHEN jsonb_typeof(frontmatter::jsonb -> 'report_aliases') = 'string'
                        THEN frontmatter::jsonb ->> 'report_aliases'
                    END
                )
        ) AS fields(scalar_val)
        WHERE fields.scalar_val IS NOT NULL
    ) AS raw_alias
    WHERE raw_alias.val IS NOT NULL
$$
"""


def upgrade() -> None:
    """Add HNSW index, stored FTS/recall columns, alias GIN, and extended stats."""
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(OBSIDIAN_NORMALIZED_ALIASES_FUNCTION_SQL)

    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_search_document")
    op.execute(
        """
        ALTER TABLE obsidian_files
        ADD COLUMN IF NOT EXISTS search_document tsvector
            GENERATED ALWAYS AS (
                to_tsvector(
                    'simple',
                    title || ' ' || body || ' ' || coalesce(project, '') || ' ' || relative_path
                )
            ) STORED NOT NULL,
        ADD COLUMN IF NOT EXISTS recall_status text
            GENERATED ALWAYS AS (
                coalesce(nullif(lower(btrim(status)), ''), 'active')
            ) STORED NOT NULL,
        ADD COLUMN IF NOT EXISTS recall_scope text
            GENERATED ALWAYS AS (
                CASE
                    WHEN alexandria_type <> 'context'
                     AND upper(nullif(btrim(frontmatter_json::jsonb ->> 'scope'), '')) IS NULL
                     AND nullif(btrim(project), '') IS NOT NULL
                    THEN 'PROJECT'
                    WHEN alexandria_type <> 'context'
                     AND upper(nullif(btrim(frontmatter_json::jsonb ->> 'scope'), '')) IS NULL
                     AND nullif(btrim(project), '') IS NULL
                    THEN 'GLOBAL'
                    ELSE upper(nullif(btrim(frontmatter_json::jsonb ->> 'scope'), ''))
                END
            ) STORED,
        ADD COLUMN IF NOT EXISTS recall_project varchar(255)
            GENERATED ALWAYS AS (nullif(btrim(project), '')) STORED,
        ADD COLUMN IF NOT EXISTS recall_workspace_id text
            GENERATED ALWAYS AS (frontmatter_json::jsonb ->> 'workspace_id') STORED,
        ADD COLUMN IF NOT EXISTS recall_agent_id text
            GENERATED ALWAYS AS (frontmatter_json::jsonb ->> 'agent_id') STORED,
        ADD COLUMN IF NOT EXISTS recall_user_id text
            GENERATED ALWAYS AS (frontmatter_json::jsonb ->> 'user_id') STORED,
        ADD COLUMN IF NOT EXISTS recall_session_id text
            GENERATED ALWAYS AS (frontmatter_json::jsonb ->> 'session_id') STORED
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_obsidian_files_search_document "
        "ON obsidian_files USING gin (search_document)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_obsidian_files_normalized_aliases "
        "ON obsidian_files USING gin (obsidian_normalized_aliases(frontmatter_json))"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_obsidian_files_recall_scope "
        "ON obsidian_files (index_status, recall_status, recall_scope, recall_project)"
    )
    op.execute(
        "CREATE STATISTICS IF NOT EXISTS st_obsidian_files_recall_meta "
        "(dependencies, mcv) ON index_status, recall_status, "
        "recall_workspace_id, recall_scope, recall_project FROM obsidian_files"
    )

    op.execute("DROP INDEX IF EXISTS ix_obsidian_chunks_search_document")
    op.execute(
        """
        ALTER TABLE obsidian_chunks
        ADD COLUMN IF NOT EXISTS search_document tsvector
        GENERATED ALWAYS AS (
            to_tsvector('simple', coalesce(heading_path, '') || ' ' || text)
        ) STORED NOT NULL
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_obsidian_chunks_search_document "
        "ON obsidian_chunks USING gin (search_document)"
    )

    op.execute("DROP INDEX IF EXISTS ix_obsidian_chunks_note_id")
    op.execute(
        "CREATE INDEX ix_obsidian_chunks_note_id ON obsidian_chunks (note_id, id)"
    )

    # Keep HNSW build single-threaded and in-memory so containers with a 64MB /dev/shm do not OOM.
    op.execute("SET LOCAL max_parallel_maintenance_workers = 0")
    op.execute("SET LOCAL maintenance_work_mem = '384MB'")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_obsidian_chunks_embedding_hnsw "
        "ON obsidian_chunks USING hnsw (embedding vector_cosine_ops) "
        "WITH (m = 24, ef_construction = 128)"
    )
    op.execute(
        "CREATE STATISTICS IF NOT EXISTS st_obsidian_chunks_embedding_meta "
        "(dependencies, mcv) ON embedding_model, embedding_dimensions, "
        "embedding_fingerprint_key FROM obsidian_chunks"
    )

    op.execute("ANALYZE obsidian_files")
    op.execute("ANALYZE obsidian_chunks")


def downgrade() -> None:
    """Restore expression FTS indexes and drop HNSW, recall, and alias artifacts."""
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("DROP STATISTICS IF EXISTS st_obsidian_chunks_embedding_meta")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_chunks_embedding_hnsw")

    op.execute("DROP INDEX IF EXISTS ix_obsidian_chunks_note_id")
    op.execute("CREATE INDEX ix_obsidian_chunks_note_id ON obsidian_chunks (note_id)")

    op.execute("DROP INDEX IF EXISTS ix_obsidian_chunks_search_document")
    op.execute("ALTER TABLE obsidian_chunks DROP COLUMN IF EXISTS search_document")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_obsidian_chunks_search_document "
        "ON obsidian_chunks USING gin ("
        "to_tsvector('simple', coalesce(heading_path, '') || ' ' || text))"
    )

    op.execute("DROP STATISTICS IF EXISTS st_obsidian_files_recall_meta")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_recall_scope")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_normalized_aliases")
    op.execute("DROP INDEX IF EXISTS ix_obsidian_files_search_document")
    op.execute(
        """
        ALTER TABLE obsidian_files
        DROP COLUMN IF EXISTS search_document,
        DROP COLUMN IF EXISTS recall_status,
        DROP COLUMN IF EXISTS recall_scope,
        DROP COLUMN IF EXISTS recall_project,
        DROP COLUMN IF EXISTS recall_workspace_id,
        DROP COLUMN IF EXISTS recall_agent_id,
        DROP COLUMN IF EXISTS recall_user_id,
        DROP COLUMN IF EXISTS recall_session_id
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_obsidian_files_search_document "
        "ON obsidian_files USING gin ("
        "to_tsvector('simple', title || ' ' || body || ' ' || "
        "coalesce(project, '') || ' ' || relative_path))"
    )

    op.execute("DROP FUNCTION IF EXISTS obsidian_normalized_aliases(json)")
