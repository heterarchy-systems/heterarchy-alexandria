"""Port for fenced sibling-chunk reads around retrieval seed chunks."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from app.memory.domain.contracts.context_recall_contracts import ContextRecallFilter
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextSearchMatch,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextChunkNeighbors:
    """Adjacent same-generation sibling chunks for one seed match."""

    prev_chunk: ContextChunkRecord | None = None
    next_chunk: ContextChunkRecord | None = None


class IContextSiblingChunkReader(ABC):
    """Fetch fenced ±1 sibling chunks for selected retrieval matches."""

    @abstractmethod
    async def fetch_sibling_chunks(
        self,
        matches: Sequence[ContextSearchMatch],
        recall_filter: ContextRecallFilter,
    ) -> dict[str, ContextChunkNeighbors]:
        """Return visible same-generation ±1 neighbors keyed by seed chunk ID.

        Args:
            matches: Selected seed matches eligible for stitching.
            recall_filter: Active recall visibility and scope boundary.

        Returns:
            Mapping from seed ``match.chunk.id`` to its fenced sibling chunks.
        """
