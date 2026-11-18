"""Application service for Obsidian graph related-note reads."""

from __future__ import annotations

from app.obsidian.domain.entities.obsidian_note import ObsidianRelatedNote
from app.obsidian.domain.repositories.index import (
    IObsidianIndexNoteRepository,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)
from app.obsidian.infrastructure.markdown.paths import safe_relative_path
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
        """Initialize ObsidianGraphService state and dependencies.

        Args:
            repository: Repository used by this operation.
            graph_reader: Optional active graph projection reader.
        """
        self._repository = repository
        self._graph_reader = graph_reader

    async def related_notes_by_path(
        self,
        relative_path: str,
        limit: int = 10,
    ) -> list[ObsidianRelatedNote]:
        """Return graph-related notes for one vault-relative path.

        Args:
            relative_path: Vault-relative Markdown path.
            limit: Maximum related-note count.
        Returns:
            Ranked graph-related notes.
        """
        graph_reader = self._require_graph_reader()
        safe_path = str(safe_relative_path(relative_path))
        note = await self._repository.get_by_path(safe_path)
        if note is None:
            raise ObsidianNotFoundError(f"Obsidian note not found: {safe_path}")
        return await self._hydrate_related(
            graph_reader=graph_reader,
            note_id=note.note_id,
            limit=limit,
        )

    async def related_notes(
        self,
        note_id: str,
        limit: int = 10,
    ) -> list[ObsidianRelatedNote]:
        """Return graph-related notes for one stable note id.

        Args:
            note_id: Stable source/target note id.
            limit: Maximum related-note count.
        Returns:
            Ranked graph-related notes.
        """
        graph_reader = self._require_graph_reader()
        note = await self._repository.get_by_id(note_id)
        if note is None:
            raise ObsidianNotFoundError(f"Obsidian note not found: {note_id}")
        return await self._hydrate_related(
            graph_reader=graph_reader,
            note_id=note_id,
            limit=limit,
        )

    def _require_graph_reader(self) -> IObsidianGraphProjectionReader:
        """Return the configured active graph projection reader.

        Returns:
            Active graph projection reader.
        """
        if self._graph_reader is None:
            raise ObsidianGraphUnavailableError(
                "Obsidian graph projection is unavailable; rebuild the PostgreSQL/Rust "
                "projection before using related-note traversal"
            )
        return self._graph_reader

    async def _hydrate_related(
        self,
        graph_reader: IObsidianGraphProjectionReader,
        note_id: str,
        limit: int,
    ) -> list[ObsidianRelatedNote]:
        """Execute hydrate related.

        Args:
            graph_reader: Active graph projection reader.
            note_id: Identifier for note.
            limit: Maximum number of items to process or return.

        Returns:
            list[ObsidianRelatedNote] result produced by hydrate related.
        """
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
