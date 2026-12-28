"""Search indexed notes with existing FTS and recent-note policy."""

from __future__ import annotations

from sqlalchemy import bindparam, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSearchQuery,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index.obsidian_index_search_repository import (
    IObsidianIndexSearchRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_query,
)
from app.obsidian.infrastructure.repositories.obsidian_fts_inputs import (
    ObsidianFtsParameter,
    build_file_conditions,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    note_from_model,
)


class ObsidianIndexSearchStore(IObsidianIndexSearchRepository):
    """Search indexed notes with existing FTS and recent-note policy."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def search(self, query: ObsidianSearchQuery) -> list[ObsidianNote]:
        """Search notes using FTS and indexed metadata filters."""
        fts_query = build_obsidian_fts_query(
            query_text=query.query,
            limit=query.limit,
            alexandria_type=query.alexandria_type,
            excluded_alexandria_types=query.excluded_alexandria_types,
            project=query.project,
            tags=query.tags,
            included_statuses=None,
            excluded_path_prefixes=None,
            extra_file_predicate=None,
            original_query_text=None,
        )
        if fts_query is None:
            return await _recent_notes(session=self._session, query=query)
        # One score per note avoids sorting and hydrating every matching chunk.
        candidates = fts_query.statement.order_by(None).limit(None).subquery()
        rank = func.max(candidates.c.rank).label("best_rank")
        hits = (
            select(candidates.c.note_id, rank)
            .group_by(candidates.c.note_id)
            .order_by(rank.desc(), candidates.c.note_id)
            .limit(bindparam("limit"))
            .subquery()
        )
        statement = (
            select(ObsidianFileORM)
            .join(hits, hits.c.note_id == ObsidianFileORM.note_id)
            .order_by(hits.c.best_rank.desc(), hits.c.note_id)
        )
        notes = await self._session.scalars(statement, fts_query.parameters)
        return [note_from_model(note) for note in notes]


async def _recent_notes(
    session: AsyncSession,
    query: ObsidianSearchQuery,
) -> list[ObsidianNote]:
    parameters: dict[str, ObsidianFtsParameter] = {
        "indexed_status": ObsidianIndexStatus.INDEXED.value
    }
    statement = (
        select(ObsidianFileORM)
        .where(
            *build_file_conditions(
                parameters=parameters,
                alexandria_type=query.alexandria_type,
                excluded_alexandria_types=query.excluded_alexandria_types,
                included_statuses=None,
                excluded_path_prefixes=None,
                project=query.project,
                tags=query.tags,
                extra_file_predicate=None,
            )
        )
        .order_by(ObsidianFileORM.modified_at.desc(), ObsidianFileORM.note_id)
        .limit(query.limit)
    )
    notes = await session.scalars(statement, parameters)
    return [note_from_model(note) for note in notes]
