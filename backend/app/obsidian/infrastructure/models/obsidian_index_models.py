"""ORM models for the rebuildable Obsidian index cache."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    DDL,
    JSON,
    Boolean,
    CheckConstraint,
    Computed,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
    text as sql_text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.shared.infrastructure.database import Base
from app.shared.infrastructure.datetime_types import UTCDateTime
from app.shared.infrastructure.embedding_vector_type import EmbeddingVectorType
from app.shared.infrastructure.identifiers import new_uuid
from app.shared.types.embedding_types import EmbeddingVector
from app.shared.types.extra_types import JSONValue

OBSIDIAN_FILE_SEARCH_DOCUMENT_SQL = (
    "to_tsvector('simple', title || ' ' || body || ' ' || "
    "coalesce(project, '') || ' ' || relative_path)"
)
OBSIDIAN_FILE_RECALL_STATUS_SQL = "coalesce(nullif(lower(btrim(status)), ''), 'active')"
OBSIDIAN_FILE_RECALL_SCOPE_SQL = (
    "CASE "
    "WHEN alexandria_type <> 'context' "
    "AND upper(nullif(btrim(frontmatter_json::jsonb ->> 'scope'), '')) IS NULL "
    "AND nullif(btrim(project), '') IS NOT NULL "
    "THEN 'PROJECT' "
    "WHEN alexandria_type <> 'context' "
    "AND upper(nullif(btrim(frontmatter_json::jsonb ->> 'scope'), '')) IS NULL "
    "AND nullif(btrim(project), '') IS NULL "
    "THEN 'GLOBAL' "
    "ELSE upper(nullif(btrim(frontmatter_json::jsonb ->> 'scope'), '')) "
    "END"
)
OBSIDIAN_FILE_RECALL_PROJECT_SQL = "nullif(btrim(project), '')"
OBSIDIAN_FILE_RECALL_WORKSPACE_ID_SQL = "frontmatter_json::jsonb ->> 'workspace_id'"
OBSIDIAN_FILE_RECALL_AGENT_ID_SQL = "frontmatter_json::jsonb ->> 'agent_id'"
OBSIDIAN_FILE_RECALL_USER_ID_SQL = "frontmatter_json::jsonb ->> 'user_id'"
OBSIDIAN_FILE_RECALL_SESSION_ID_SQL = "frontmatter_json::jsonb ->> 'session_id'"
OBSIDIAN_CHUNK_SEARCH_DOCUMENT_SQL = (
    "to_tsvector('simple', coalesce(heading_path, '') || ' ' || text)"
)
OBSIDIAN_FILES_RECALL_STATS_SQL = (
    "CREATE STATISTICS IF NOT EXISTS st_obsidian_files_recall_meta "
    "(dependencies, mcv) ON index_status, recall_status, "
    "recall_workspace_id, recall_scope, recall_project FROM obsidian_files"
)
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


class ObsidianFileORM(Base):
    """Indexed Obsidian Markdown note metadata."""

    __tablename__ = "obsidian_files"

    note_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    relative_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    alexandria_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    project: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    frontmatter_json: Mapped[dict[str, JSONValue]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    index_status: Mapped[str] = mapped_column(String(32), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    modified_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    revision_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    indexed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    search_document: Mapped[str] = deferred(
        mapped_column(
            TSVECTOR(),
            Computed(OBSIDIAN_FILE_SEARCH_DOCUMENT_SQL, persisted=True),
            nullable=False,
        )
    )
    recall_status: Mapped[str] = deferred(
        mapped_column(
            Text,
            Computed(OBSIDIAN_FILE_RECALL_STATUS_SQL, persisted=True),
            nullable=False,
        )
    )
    recall_created_at: Mapped[str | None] = deferred(
        mapped_column(
            Text,
            Computed("nullif(frontmatter_json ->> 'created_at', '')", persisted=True),
        )
    )
    recall_visibility: Mapped[str] = deferred(
        mapped_column(
            Text,
            Computed(
                "coalesce(upper(btrim(frontmatter_json ->> 'visibility')), 'GLOBAL')",
                persisted=True,
            ),
            nullable=False,
        )
    )
    recall_is_daily: Mapped[bool] = deferred(
        mapped_column(
            Boolean,
            Computed(
                "(frontmatter_json ->> 'compact_granularity') IS NOT DISTINCT FROM 'daily' "
                "OR (frontmatter_json ->> 'document_type') IS NOT DISTINCT FROM 'daily-temporal-compact'",
                persisted=True,
            ),
            nullable=False,
        )
    )
    recall_scope: Mapped[str | None] = deferred(
        mapped_column(
            Text,
            Computed(OBSIDIAN_FILE_RECALL_SCOPE_SQL, persisted=True),
            nullable=True,
        )
    )
    recall_project: Mapped[str | None] = deferred(
        mapped_column(
            String(255),
            Computed(OBSIDIAN_FILE_RECALL_PROJECT_SQL, persisted=True),
            nullable=True,
        )
    )
    recall_workspace_id: Mapped[str | None] = deferred(
        mapped_column(
            Text,
            Computed(OBSIDIAN_FILE_RECALL_WORKSPACE_ID_SQL, persisted=True),
            nullable=True,
        )
    )
    recall_agent_id: Mapped[str | None] = deferred(
        mapped_column(
            Text,
            Computed(OBSIDIAN_FILE_RECALL_AGENT_ID_SQL, persisted=True),
            nullable=True,
        )
    )
    recall_user_id: Mapped[str | None] = deferred(
        mapped_column(
            Text,
            Computed(OBSIDIAN_FILE_RECALL_USER_ID_SQL, persisted=True),
            nullable=True,
        )
    )
    recall_session_id: Mapped[str | None] = deferred(
        mapped_column(
            Text,
            Computed(OBSIDIAN_FILE_RECALL_SESSION_ID_SQL, persisted=True),
            nullable=True,
        )
    )

    __table_args__ = (
        UniqueConstraint("relative_path", name="uq_obsidian_files_path"),
        Index(
            "ix_context_content_owner", "content_hash", "recall_scope", "recall_project"
        ),
        Index("ix_obsidian_files_title", "title"),
        Index(
            "ix_obsidian_files_date",
            sql_text("(frontmatter_json ->> 'date')"),
            postgresql_using="hash",
        ),
        Index(
            "ix_obsidian_files_week",
            sql_text("(frontmatter_json ->> 'week')"),
            postgresql_using="hash",
        ),
        Index(
            "ix_obsidian_files_entity",
            sql_text("btrim(frontmatter_json ->> 'entity')"),
            postgresql_using="hash",
        ),
        Index(
            "ix_obsidian_files_search_document",
            "search_document",
            postgresql_using="gin",
        ),
        Index(
            "ix_obsidian_files_normalized_aliases",
            func.obsidian_normalized_aliases(frontmatter_json),
            postgresql_using="gin",
        ),
        Index(
            "ix_obsidian_files_recall_scope",
            "index_status",
            "recall_status",
            "recall_scope",
            "recall_project",
        ),
    )


class ObsidianContextRevisionORM(Base):
    """Prior dated Context data with the server-observed half-open interval."""

    __tablename__ = "obsidian_context_revisions"
    __table_args__ = (
        CheckConstraint("seen_at < replaced_at", name="ck_context_revision_window"),
    )

    note_id: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("obsidian_files.note_id", ondelete="CASCADE"),
        primary_key=True,
    )
    seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), primary_key=True)
    replaced_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    snapshot: Mapped[str] = mapped_column(Text, nullable=False)


class ObsidianChunkORM(Base):
    """Indexed text chunk for one Obsidian note."""

    __tablename__ = "obsidian_chunks"

    id: Mapped[str] = mapped_column(String(255), primary_key=True, default=new_uuid)
    note_id: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("obsidian_files.note_id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding: Mapped[EmbeddingVector | None] = deferred(
        mapped_column(EmbeddingVectorType(), nullable=True)
    )
    embedding_fingerprint_key: Mapped[str | None] = mapped_column(
        String(1024), nullable=True
    )
    embedding_indexed_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    search_document: Mapped[str] = deferred(
        mapped_column(
            TSVECTOR(),
            Computed(OBSIDIAN_CHUNK_SEARCH_DOCUMENT_SQL, persisted=True),
            nullable=False,
        )
    )

    __table_args__ = (
        Index("ix_obsidian_chunks_note_id", "note_id", "id"),
        Index(
            "ix_obsidian_chunks_active_fp_key",
            "embedding_fingerprint_key",
            postgresql_where=sql_text("token_count > 0"),
        ),
        Index(
            "ix_obsidian_chunks_pending",
            embedding_indexed_at.asc().nulls_first(),
            "created_at",
            "id",
            postgresql_include=["note_id"],
            postgresql_where=sql_text(
                "token_count > 0 AND (embedding IS NULL OR embedding_fingerprint_key IS NULL)"
            ),
        ),
        Index(
            "ix_obsidian_chunks_search_document",
            "search_document",
            postgresql_using="gin",
        ),
        Index(
            "ix_obsidian_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_with={"m": 24, "ef_construction": 128},
        ),
    )


class ObsidianEdgeORM(Base):
    """Indexed graph edge derived from canonical Markdown."""

    __tablename__ = "obsidian_edges"

    edge_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_note_id: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("obsidian_files.note_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_note_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    target_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    relation: Mapped[str] = mapped_column(String(64), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    source_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    indexed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


event.listen(
    ObsidianFileORM.__table__,
    "before_create",
    DDL(OBSIDIAN_NORMALIZED_ALIASES_FUNCTION_SQL).execute_if(dialect="postgresql"),
)
event.listen(
    ObsidianFileORM.__table__,
    "after_create",
    DDL(OBSIDIAN_FILES_RECALL_STATS_SQL).execute_if(dialect="postgresql"),
)
event.listen(
    ObsidianChunkORM.__table__,
    "before_create",
    DDL("CREATE EXTENSION IF NOT EXISTS vector").execute_if(dialect="postgresql"),
)
