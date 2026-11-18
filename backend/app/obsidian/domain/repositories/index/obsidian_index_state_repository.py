"""Indexed-note inventory and revision observations."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
)


class IObsidianIndexStateRepository(ABC):
    """Indexed-note inventory and revision observations."""

    @abstractmethod
    async def count_by_status(self) -> tuple[int, int, int]:
        """Return indexed, stale, and error note counts.

        Returns:
            Tuple of indexed, stale, and error note counts.
        """

    @abstractmethod
    async def list_indexed_notes(self) -> tuple[ObsidianNote, ...]:
        """Return all currently indexed managed notes in deterministic order.

        Returns:
            Immutable sequence of indexed notes ordered for repeatable scans.
        """

    @abstractmethod
    async def projection_source_revision(self) -> str:
        """Return a cheap revision token for the current indexed-note source.

        Returns:
            Deterministic revision token derived from indexed projection inputs.
        """
