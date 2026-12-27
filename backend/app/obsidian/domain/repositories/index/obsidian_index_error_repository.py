"""Structured indexing error persistence and diagnostics."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.obsidian.domain.entities.obsidian_note import ObsidianIndexError


class IObsidianIndexErrorRepository(ABC):
    """Structured indexing error persistence and diagnostics."""

    @abstractmethod
    async def record_index_error(self, error: ObsidianIndexError) -> None:
        """Persist one structured reindex error in the rebuildable index.

        Args:
            error: Structured note indexing failure.
        """

    @abstractmethod
    async def clear_index_errors(self, note_paths: tuple[str, ...]) -> None:
        """Remove resolved structured errors for readable note paths."""

    @abstractmethod
    async def list_index_errors(self, limit: int = 20) -> list[ObsidianIndexError]:
        """Return recent structured reindex errors."""
