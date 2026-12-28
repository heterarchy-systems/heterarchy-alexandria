"""Indexed note lookup and Context duplicate detection."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianContextDuplicateQuery,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
)


class IObsidianIndexNoteRepository(ABC):
    """Indexed note lookup and Context duplicate detection."""

    @abstractmethod
    async def get_by_id(
        self, note_id: str, *, include_body: bool = True
    ) -> ObsidianNote | None:
        """Read one indexed note by stable id.

        Returns:
            Note entity when found.
        """

    @abstractmethod
    async def get_by_ids(
        self, note_ids: tuple[str, ...], include_body: bool = True
    ) -> tuple[ObsidianNote, ...]:
        """Read found indexed notes for one bounded set of stable ids."""

    @abstractmethod
    async def get_by_path(
        self, relative_path: str, *, include_body: bool = True
    ) -> ObsidianNote | None:
        """Read one indexed note by vault-relative path.

        Returns:
            Note entity when found.
        """

    @abstractmethod
    async def find_context_duplicate(
        self,
        query: ObsidianContextDuplicateQuery,
    ) -> ObsidianNote | None:
        """Return an indexed Context with the same identity and content hash.

        Returns:
            Existing duplicate Context when found.
        """

    async def list_identity_candidates(
        self, project: str, entity: str
    ) -> tuple[ObsidianNote, ...] | None:
        """Return body-less indexed notes for a project when all rows are INDEXED.

        Returns:
            Indexed notes without body text, or None when non-INDEXED rows exist.
        """
        del project, entity
        return None
