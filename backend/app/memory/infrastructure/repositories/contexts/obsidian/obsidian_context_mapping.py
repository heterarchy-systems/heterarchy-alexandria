"""Map Obsidian index rows into Context RAG read models."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.orm import load_only
from sqlalchemy.orm.interfaces import ORMOption

from app.memory.application.integration.obsidian_context_read_mapper import (
    OBSIDIAN_CONTEXT_ID_PREFIX,
    context_record_from_obsidian_note,
)
from app.memory.application.retrieval.planning.context_scope_filter import (
    context_matches_scope,
)
from app.memory.domain.contracts.context_recall_contracts import ContextRecallFilter
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
)
from app.memory.domain.types.context_payload_types import ContextMetadataPayload
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    note_from_model,
)
from app.shared.types.types_convert_utils import aware_utc_datetime

OBSIDIAN_CHUNK_ID_PREFIX = "obsidian-chunk:"
DEFAULT_EXCLUDED_OBSIDIAN_RECALL_PREFIXES = ("_Ops/",)


def matches_context_filters(
    note: ObsidianFileORM,
    context: ContextRecord,
    recall_filter: ContextRecallFilter,
) -> bool:
    """Recheck the hydrated note against the same boundary used to select it."""
    return (
        (recall_filter.kind is None or context.kind == recall_filter.kind)
        and is_recall_visible(note, recall_filter.lifecycle_statuses)
        and context_matches_scope(context, recall_filter.scope_identity)
    )


def is_recall_visible(
    note: ObsidianFileORM,
    include_lifecycle_statuses: Sequence[ContextRecallLifecycleStatus] | None,
) -> bool:
    """Return whether a note is safe and lifecycle-eligible for recall.

    Returns:
        True when index, type, path, and lifecycle checks all allow recall.
    """
    if note.index_status != ObsidianIndexStatus.INDEXED.value:
        return False
    normalized_status = note.status.strip().lower() or "active"
    allowed_statuses = ContextRecallLifecycleStatus.obsidian_values(
        include_lifecycle_statuses
    )
    if normalized_status not in allowed_statuses:
        return False
    if note.relative_path.startswith(DEFAULT_EXCLUDED_OBSIDIAN_RECALL_PREFIXES):
        return False
    return "/_Ops/" not in note.relative_path


def match_from_obsidian_rows(
    note: ObsidianFileORM,
    chunk: ObsidianChunkORM,
    context: ContextRecord,
    score: float,
    fts_score: float | None,
    vector_score: float | None,
    why_retrieved: str,
) -> ContextSearchMatch:
    """Build a context match from Obsidian rows."""
    chunk_record = chunk_record_from_obsidian_row(chunk, title=note.title)
    return ContextSearchMatch(
        context=context,
        chunk=chunk_record,
        score=score,
        fts_score=fts_score,
        vector_score=vector_score,
        why_retrieved=why_retrieved,
        graph_score=None,
    )


def obsidian_file_metadata_load_only() -> ORMOption:
    """Return a SQLAlchemy ``load_only`` option excluding ``body`` and TOAST vectors.

    Returns:
        ORM loader option selecting only metadata columns on ``ObsidianFileORM``.
    """
    return load_only(
        ObsidianFileORM.note_id,
        ObsidianFileORM.relative_path,
        ObsidianFileORM.alexandria_type,
        ObsidianFileORM.title,
        ObsidianFileORM.status,
        ObsidianFileORM.tags,
        ObsidianFileORM.project,
        ObsidianFileORM.source,
        ObsidianFileORM.content_hash,
        ObsidianFileORM.source_hash,
        ObsidianFileORM.frontmatter_json,
        ObsidianFileORM.index_status,
        ObsidianFileORM.error_message,
        ObsidianFileORM.size_bytes,
        ObsidianFileORM.modified_at,
        ObsidianFileORM.indexed_at,
        ObsidianFileORM.revision_seen_at,
    )


def obsidian_chunk_metadata_load_only() -> ORMOption:
    """Return a SQLAlchemy ``load_only`` option excluding ``embedding`` and tsvector.

    Returns:
        ORM loader option selecting only non-vector chunk columns on ``ObsidianChunkORM``.
    """
    return load_only(
        ObsidianChunkORM.id,
        ObsidianChunkORM.note_id,
        ObsidianChunkORM.chunk_index,
        ObsidianChunkORM.heading_path,
        ObsidianChunkORM.text,
        ObsidianChunkORM.token_count,
        ObsidianChunkORM.content_hash,
        ObsidianChunkORM.created_at,
    )


def context_record_from_obsidian_row(
    note: ObsidianFileORM,
    *,
    fallback_summary: str = "",
) -> ContextRecord:
    """Build a metadata-only context record from an Obsidian row.

    Args:
        note: Obsidian note metadata row loaded without ``body``.
        fallback_summary: Optional chunk text used when frontmatter has no summary.

    Returns:
        Context record mapped without detoasting ``body`` or re-hashing over FFI.
    """
    return context_record_from_obsidian_note(
        note_from_model(note, include_body=False),
        verify_body_hash=False,
        fallback_summary=fallback_summary,
    )


def chunk_record_from_obsidian_row(
    chunk: ObsidianChunkORM,
    title: str,
) -> ContextChunkRecord:
    """Build a chunk record from an Obsidian row."""
    metadata = ContextMetadataPayload(
        source_surface="obsidian_vault",
        obsidian_note_id=chunk.note_id,
        title=title,
        heading=chunk.heading_path,
    )
    return ContextChunkRecord(
        id=f"{OBSIDIAN_CHUNK_ID_PREFIX}{chunk.id}",
        context_id=f"{OBSIDIAN_CONTEXT_ID_PREFIX}{chunk.note_id}",
        chunk_index=chunk.chunk_index,
        heading=chunk.heading_path,
        content=chunk.text,
        token_count=chunk.token_count,
        content_hash=chunk.content_hash,
        chunk_metadata=metadata,
        created_at=aware_utc_datetime(chunk.created_at),
    )


def raw_obsidian_chunk_id(chunk_id: str) -> str:
    """Resolve the raw Obsidian chunk identifier."""
    return chunk_id.removeprefix(OBSIDIAN_CHUNK_ID_PREFIX)
