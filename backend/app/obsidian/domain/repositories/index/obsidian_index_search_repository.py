"""Indexed FTS and recent-note retrieval."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSearchQuery,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianSearchHit,
)


class IObsidianIndexSearchRepository(ABC):
    """Indexed FTS and recent-note retrieval."""

    @abstractmethod
    async def search(self, query: ObsidianSearchQuery) -> list[ObsidianSearchHit]:
        """Search indexed notes using the PostgreSQL FTS index.

        Args:
            query: Search filters and query text.

        Returns:
            Ranked search hits.
        """
