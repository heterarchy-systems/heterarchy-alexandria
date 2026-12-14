"""Indexed-note status count observations."""

from __future__ import annotations

from abc import ABC, abstractmethod


class IObsidianIndexStateRepository(ABC):
    """Indexed-note status count observations."""

    @abstractmethod
    async def count_by_status(self) -> tuple[int, int, int]:
        """Return indexed, stale, and error note counts.

        Returns:
            Tuple of indexed, stale, and error note counts.
        """
