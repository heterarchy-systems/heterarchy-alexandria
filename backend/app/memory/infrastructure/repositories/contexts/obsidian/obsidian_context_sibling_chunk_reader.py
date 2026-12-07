"""Fenced single-SELECT SQLAlchemy sibling-chunk reader for Obsidian notes."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.memory.application.integration.obsidian_context_read_mapper import (
    OBSIDIAN_CONTEXT_ID_PREFIX,
)
from app.memory.domain.contracts.context_recall_contracts import ContextRecallFilter
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.repositories.contexts.context_sibling_chunk_reader import (
    ContextChunkNeighbors,
    IContextSiblingChunkReader,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    OBSIDIAN_CHUNK_ID_PREFIX,
    chunk_record_from_obsidian_row,
    context_record_from_obsidian_row,
    matches_context_filters,
    raw_obsidian_chunk_id,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    _obsidian_scope_recall_clause,
    _recall_visibility_conditions,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.shared.types.types_convert_utils import aware_utc_datetime


class ObsidianContextSiblingChunkReader(IContextSiblingChunkReader):
    """Load same-generation ±1 sibling chunks for Obsidian matches in one query."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize the request-scoped sibling chunk reader.

        Args:
            session: Active request-scoped PostgreSQL session.
        """
        self._session = session

    async def fetch_sibling_chunks(
        self,
        matches: Sequence[ContextSearchMatch],
        recall_filter: ContextRecallFilter,
    ) -> dict[str, ContextChunkNeighbors]:
        """Fetch fenced ±1 sibling chunks using a single PostgreSQL SELECT.

        Args:
            matches: Selected seed matches eligible for stitching.
            recall_filter: Active recall visibility and scope boundary.

        Returns:
            Mapping from seed ``match.chunk.id`` to verified same-generation neighbors.
        """
        obsidian_targets = [
            (match, note_id)
            for match in matches
            if (note_id := _match_obsidian_note_id(match)) is not None
            and match.chunk.chunk_index >= 0
        ]
        if not obsidian_targets:
            return {}

        candidate_pairs_list: list[tuple[str, int]] = []
        for match, note_id in obsidian_targets:
            seed_index = match.chunk.chunk_index
            if seed_index > 0:
                candidate_pairs_list.append((note_id, seed_index - 1))
            candidate_pairs_list.append((note_id, seed_index))
            candidate_pairs_list.append((note_id, seed_index + 1))
        candidate_pairs = tuple(dict.fromkeys(candidate_pairs_list))

        scope_filter = recall_filter.scope_identity
        statement = (
            select(ObsidianChunkORM, ObsidianFileORM)
            .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
            .options(
                load_only(
                    ObsidianChunkORM.id,
                    ObsidianChunkORM.note_id,
                    ObsidianChunkORM.chunk_index,
                    ObsidianChunkORM.heading_path,
                    ObsidianChunkORM.text,
                    ObsidianChunkORM.token_count,
                    ObsidianChunkORM.content_hash,
                    ObsidianChunkORM.created_at,
                )
            )
            .where(
                tuple_(ObsidianChunkORM.note_id, ObsidianChunkORM.chunk_index).in_(
                    candidate_pairs
                ),
                *_recall_visibility_conditions(recall_filter.lifecycle_statuses),
            )
            .where(_obsidian_scope_recall_clause(scope_filter))
        )
        rows = (
            await self._session.execute(
                statement,
                scope_filter.sql_parameters(),
            )
        ).all()

        rows_by_key: dict[
            tuple[str, int], list[tuple[ObsidianChunkORM, ObsidianFileORM]]
        ] = {}
        for chunk_row, note_row in rows:
            rows_by_key.setdefault(
                (chunk_row.note_id, chunk_row.chunk_index), []
            ).append((chunk_row, note_row))

        contexts_by_note_id: dict[str, ContextRecord] = {}
        neighbors: dict[str, ContextChunkNeighbors] = {}
        for match, note_id in obsidian_targets:
            seed_index = match.chunk.chunk_index
            expected_raw_id = raw_obsidian_chunk_id(match.chunk.id)
            seed_entry = _matching_seed_row(
                rows_by_key.get((note_id, seed_index), ()),
                raw_chunk_id=expected_raw_id,
                content_hash=match.chunk.content_hash,
            )
            if seed_entry is None:
                continue
            seed_row, seed_note = seed_entry
            context = contexts_by_note_id.get(note_id)
            if context is None:
                context = context_record_from_obsidian_row(seed_note)
                contexts_by_note_id[note_id] = context
            if not matches_context_filters(
                seed_note,
                context,
                recall_filter.kind,
                scope_filter,
                project=scope_filter.project,
                include_lifecycle_statuses=recall_filter.lifecycle_statuses,
            ):
                continue
            seed_created_at = aware_utc_datetime(seed_row.created_at)
            prev_chunk = _fenced_neighbor_chunk(
                rows_by_key.get((note_id, seed_index - 1), ())
                if seed_index > 0
                else (),
                seed_created_at=seed_created_at,
            )
            next_chunk = _fenced_neighbor_chunk(
                rows_by_key.get((note_id, seed_index + 1), ()),
                seed_created_at=seed_created_at,
            )
            if prev_chunk is not None or next_chunk is not None:
                neighbors[match.chunk.id] = ContextChunkNeighbors(
                    prev_chunk=prev_chunk,
                    next_chunk=next_chunk,
                )
        return neighbors


def _match_obsidian_note_id(match: ContextSearchMatch) -> str | None:
    """Return the raw Obsidian note ID when the match is backed by an Obsidian chunk."""
    if not match.chunk.id.startswith(OBSIDIAN_CHUNK_ID_PREFIX):
        return None
    chunk_note_id = match.chunk.chunk_metadata.get("obsidian_note_id")
    if isinstance(chunk_note_id, str) and chunk_note_id.strip():
        return chunk_note_id.strip()
    context_note_id = match.context.context_metadata.get("obsidian_note_id")
    if isinstance(context_note_id, str) and context_note_id.strip():
        return context_note_id.strip()
    if match.context.id.startswith(OBSIDIAN_CONTEXT_ID_PREFIX):
        raw = match.context.id.removeprefix(OBSIDIAN_CONTEXT_ID_PREFIX).strip()
        return raw or None
    return None


def _matching_seed_row(
    candidates: Sequence[tuple[ObsidianChunkORM, ObsidianFileORM]],
    *,
    raw_chunk_id: str,
    content_hash: str,
) -> tuple[ObsidianChunkORM, ObsidianFileORM] | None:
    """Locate the exact persisted seed row verifying ID and content hash."""
    for chunk_row, note_row in candidates:
        if chunk_row.id == raw_chunk_id and chunk_row.content_hash == content_hash:
            return (chunk_row, note_row)
    return None


def _fenced_neighbor_chunk(
    candidates: Sequence[tuple[ObsidianChunkORM, ObsidianFileORM]],
    *,
    seed_created_at: datetime,
) -> ContextChunkRecord | None:
    """Return a single unambiguous neighbor matching the seed's generation timestamp."""
    matching = [
        (chunk_row, note_row)
        for chunk_row, note_row in candidates
        if aware_utc_datetime(chunk_row.created_at) == seed_created_at
    ]
    if len(matching) != 1:
        return None
    chunk_row, note_row = matching[0]
    if not chunk_row.text.strip():
        return None
    return chunk_record_from_obsidian_row(chunk_row, title=note_row.title)
