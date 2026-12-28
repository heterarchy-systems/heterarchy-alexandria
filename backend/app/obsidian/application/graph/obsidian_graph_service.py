"""Application service for Obsidian graph related-note reads."""

from __future__ import annotations

from app.obsidian.domain.entities.obsidian_note import ObsidianRelatedNote
from app.obsidian.domain.repositories.index import (
    IObsidianIndexNoteRepository,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianGraphUnavailableError,
    ObsidianNotFoundError,
)


class ObsidianGraphService:
    """Hydrate graph-provider relationships from the PostgreSQL note index."""

    def __init__(
        self,
        repository: IObsidianIndexNoteRepository,
        graph_reader: IObsidianGraphProjectionReader | None,
    ) -> None:
        self._repository = repository
        self._graph_reader = graph_reader

    async def related_notes(
        self,
        note_id: str,
        limit: int = 10,
    ) -> list[ObsidianRelatedNote]:
        """Return graph-related notes for one stable note id."""
        graph_reader = self._graph_reader
        if graph_reader is None:
            raise ObsidianGraphUnavailableError(
                "Obsidian graph projection is unavailable; rebuild the PostgreSQL/Rust "
                "projection before using related-note traversal"
            )
        if await self._repository.get_by_id(note_id, include_body=False) is None:
            raise ObsidianNotFoundError(f"Obsidian note not found: {note_id}")
        graph_results = await graph_reader.related_notes(
            note_id=note_id,
            limit=limit,
        )
        if not graph_results:
            return []
        note_ids = tuple(dict.fromkeys(result.note_id for result in graph_results))
        notes_by_id = {
            note.note_id: note for note in await self._repository.get_by_ids(note_ids)
        }
        hydrated: list[ObsidianRelatedNote] = []
        for result in graph_results:
            note = notes_by_id.get(result.note_id)
            if note is None:
                continue
            hydrated.append(
                ObsidianRelatedNote(
                    note=note,
                    relation=result.relation,
                    source_kind=result.source_kind,
                    direction=result.direction.value,
                    score=result.score,
                    edge_id=result.edge_id,
                )
            )
        return hydrated
