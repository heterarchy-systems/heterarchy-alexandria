"""PostgreSQL hydration adapter for graph-discovered Obsidian Context candidates."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    context_is_current,
)
from app.memory.domain.contracts.context_recall_contracts import ContextRecallFilter
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_hydrator import (
    ContextGraphHydratedCandidate,
    IContextGraphCandidateHydrator,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    chunk_record_from_obsidian_row,
    context_record_from_obsidian_row,
    matches_context_filters,
    obsidian_file_metadata_load_only,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_query_store import (
    representative_chunks,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    _recall_visibility_conditions,
    obsidian_scope_recall_clause,
    recall_note_clause,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)

_MAX_GRAPH_HYDRATION_IDS = 8
_MAX_GRAPH_BRIDGE_VISIBILITY_IDS = 64


class ObsidianGraphCandidateHydrator(IContextGraphCandidateHydrator):
    """Restore graph-selected notes and representative indexed chunks."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def hydrate(
        self,
        note_ids: tuple[str, ...],
        recall_filter: ContextRecallFilter,
    ) -> tuple[ContextGraphHydratedCandidate, ...]:
        """Hydrate at most one nonempty chunk with its eligible note per candidate.

        Raises:
            ValueError: If caller exceeds the bounded graph hydration contract.
        """
        unique_ids = tuple(dict.fromkeys(note_ids))
        if not unique_ids:
            return ()
        if len(unique_ids) > _MAX_GRAPH_HYDRATION_IDS:
            raise ValueError(
                f"GRAPH_CANDIDATE_HYDRATION_LIMIT_EXCEEDED: max {_MAX_GRAPH_HYDRATION_IDS}"
            )
        by_note = await representative_chunks(
            session=self._session,
            recall_filter=recall_filter,
            predicate=ObsidianFileORM.note_id.in_(unique_ids),
            limit=len(unique_ids),
        )
        hydrated: list[ContextGraphHydratedCandidate] = []
        for note_id in unique_ids:
            pair = by_note.get(note_id)
            if pair is None:
                continue
            note, chunk = pair
            context = context_record_from_obsidian_row(
                note,
                fallback_summary=chunk.text,
            )
            if not matches_context_filters(
                note, context, recall_filter
            ) or not context_is_current(context):
                continue
            hydrated.append(
                ContextGraphHydratedCandidate(
                    note_id=note_id,
                    context=context,
                    chunk=chunk_record_from_obsidian_row(chunk, title=note.title),
                )
            )
        return tuple(hydrated)

    async def visible_note_ids(
        self,
        note_ids: Sequence[str],
        recall_filter: ContextRecallFilter,
    ) -> frozenset[str]:
        """Return the subset of note IDs visible under the active recall filter.

        Raises:
            ValueError: If caller exceeds the bounded bridge visibility contract.
        """
        unique_ids = tuple(dict.fromkeys(note_ids))
        if not unique_ids:
            return frozenset()
        if len(unique_ids) > _MAX_GRAPH_BRIDGE_VISIBILITY_IDS:
            raise ValueError(
                "GRAPH_BRIDGE_VISIBILITY_LIMIT_EXCEEDED: "
                f"max {_MAX_GRAPH_BRIDGE_VISIBILITY_IDS}"
            )
        scope_filter = recall_filter.scope_identity
        note_statement = (
            select(ObsidianFileORM)
            .options(obsidian_file_metadata_load_only())
            .where(
                ObsidianFileORM.note_id.in_(unique_ids),
                *_recall_visibility_conditions(recall_filter.lifecycle_statuses),
                recall_note_clause(recall_filter),
            )
            .where(obsidian_scope_recall_clause(scope_filter))
        )
        notes = (
            await self._session.scalars(
                note_statement,
                scope_filter.sql_parameters(),
            )
        ).all()
        visible: set[str] = set()
        for note in notes:
            context = context_record_from_obsidian_row(note)
            if matches_context_filters(
                note, context, recall_filter
            ) and context_is_current(context):
                visible.add(note.note_id)
        return frozenset(visible)
