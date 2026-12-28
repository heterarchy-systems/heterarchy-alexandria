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
from app.obsidian.domain.repositories.index.obsidian_index_search_repository import (
    IObsidianIndexSearchRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    single_fts_statement,
)
from app.obsidian.infrastructure.repositories.obsidian_fts_inputs import (
    fts_parameters,
    note_search_conditions,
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
        conditions = note_search_conditions(query)
        parameters = fts_parameters((query.query,), None, query.limit)
        if parameters is None:
            recent = (
                select(ObsidianFileORM)
                .where(*conditions)
                .order_by(ObsidianFileORM.modified_at.desc(), ObsidianFileORM.note_id)
                .limit(query.limit)
            )
            return [
                note_from_model(note) for note in await self._session.scalars(recent)
            ]
        # Take the best score per note before applying the note limit.
        candidates = (
            single_fts_statement(conditions).order_by(None).limit(None).subquery()
        )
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
        notes = await self._session.scalars(statement, parameters)
        return [note_from_model(note) for note in notes]
