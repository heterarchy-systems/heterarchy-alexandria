"""Search indexed notes with existing FTS and recent-note policy."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSearchQuery,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianSearchHit,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index.obsidian_index_search_repository import (
    IObsidianIndexSearchRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_query,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    matches_tags,
    note_from_model,
    obsidian_excerpt,
)
from app.shared.infrastructure.postgres_fts_relevance import (
    postgres_fts_rank_to_score,
)


class ObsidianIndexSearchStore(IObsidianIndexSearchRepository):
    """Search indexed notes with existing FTS and recent-note policy."""

    def __init__(self, session: AsyncSession) -> None:
        """Create the query store.

        Args:
            session: Active async database session.
        """
        self._session = session

    async def search(self, query: ObsidianSearchQuery) -> list[ObsidianSearchHit]:
        """Search notes using FTS and indexed metadata filters.

        Args:
            query: Search filters and query text.

        Returns:
            Ranked search hits.
        """
        fts_query = build_obsidian_fts_query(
            query_text=query.query,
            limit=query.limit,
            alexandria_type=query.alexandria_type,
            excluded_alexandria_types=query.excluded_alexandria_types,
            project=query.project,
            tags=query.tags,
        )
        if fts_query is None:
            return await _recent_notes(session=self._session, query=query)
        candidate_statement = fts_query.statement.limit(None).subquery()
        best_chunk_per_note = (
            select(
                candidate_statement.c.id,
                candidate_statement.c.note_id,
                candidate_statement.c.rank,
            )
            .distinct(candidate_statement.c.note_id)
            .order_by(candidate_statement.c.note_id, candidate_statement.c.rank.desc())
            .subquery()
        )
        statement = (
            select(
                best_chunk_per_note.c.id,
                best_chunk_per_note.c.note_id,
                best_chunk_per_note.c.rank,
            )
            .order_by(best_chunk_per_note.c.rank.desc())
            .limit(query.limit)
        )
        rows = await self._session.execute(
            statement=statement,
            params={
                key: value
                for key, value in fts_query.parameters.items()
                if key != "limit"
            },
        )
        ranked_rows = [
            (str(chunk_id), str(note_id), float(rank))
            for chunk_id, note_id, rank in rows.all()
        ]
        if not ranked_rows:
            return []
        note_ids = {note_id for _, note_id, _ in ranked_rows}
        chunk_ids = {chunk_id for chunk_id, _, _ in ranked_rows}
        note_models = (
            await self._session.scalars(
                select(ObsidianFileORM).where(ObsidianFileORM.note_id.in_(note_ids))
            )
        ).all()
        notes = {model.note_id: note_from_model(model) for model in note_models}
        chunk_rows = (
            await self._session.execute(
                select(
                    ObsidianChunkORM.id,
                    ObsidianChunkORM.text,
                    ObsidianChunkORM.heading_path,
                ).where(ObsidianChunkORM.id.in_(chunk_ids))
            )
        ).all()
        chunks = {
            str(chunk_id): (str(text), heading_path)
            for chunk_id, text, heading_path in chunk_rows
        }
        hits: list[ObsidianSearchHit] = []
        for chunk_id, note_id, rank in ranked_rows:
            note = notes.get(note_id)
            if note is None:
                continue
            if note.index_status != ObsidianIndexStatus.INDEXED:
                continue
            chunk = chunks.get(chunk_id)
            chunk_text = note.body if chunk is None else chunk[0]
            heading_path = None if chunk is None else chunk[1]
            excerpt = obsidian_excerpt(chunk_text)
            hits.append(
                ObsidianSearchHit(
                    note=note,
                    excerpt=excerpt,
                    score=postgres_fts_rank_to_score(rank),
                    chunk_id=chunk_id,
                    heading_path=heading_path,
                )
            )
        return hits


async def _recent_notes(
    session: AsyncSession,
    query: ObsidianSearchQuery,
) -> list[ObsidianSearchHit]:
    """Execute recent notes.

    Args:
        session: Active session used by this operation.
        query: Query used by this operation.

    Returns:
        list[ObsidianSearchHit] result produced by recent notes.
    """
    statement = select(ObsidianFileORM).where(
        ObsidianFileORM.index_status == ObsidianIndexStatus.INDEXED.value
    )
    if query.alexandria_type is not None:
        statement = statement.where(
            ObsidianFileORM.alexandria_type == query.alexandria_type.value
        )
    if query.excluded_alexandria_types:
        statement = statement.where(
            ObsidianFileORM.alexandria_type.not_in(
                [note_type.value for note_type in query.excluded_alexandria_types]
            )
        )
    if query.project is not None:
        statement = statement.where(ObsidianFileORM.project == query.project)
    statement = statement.order_by(ObsidianFileORM.modified_at.desc()).limit(
        query.limit
    )
    rows = await session.execute(statement)
    return [
        ObsidianSearchHit(
            note=note_from_model(model),
            excerpt=obsidian_excerpt(model.body),
            score=0.0,
        )
        for model in rows.scalars().all()
        if matches_tags(tags=model.tags, required=query.tags)
    ]
