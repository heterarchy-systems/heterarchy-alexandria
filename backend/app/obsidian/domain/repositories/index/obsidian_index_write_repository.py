"""Atomic index mutations on the caller-owned session."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianNoteIndex,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote


class IObsidianIndexWriteRepository(ABC):
    """Atomic index mutations on the caller-owned session."""

    @abstractmethod
    async def upsert_note(self, payload: ObsidianNoteIndex) -> ObsidianNote:
        """Create or update one indexed note and its chunks.

        Args:
            payload: Indexed note payload.

        Returns:
            Persisted note entity.
        """

    @abstractmethod
    async def mark_documents_stale(self, relative_paths: tuple[str, ...]) -> int:
        """Discard indexed notes removed from the canonical scan.

        Args:
            relative_paths: Paths removed per the compile plan.

        Returns:
            Number of note indexes discarded.
        """
