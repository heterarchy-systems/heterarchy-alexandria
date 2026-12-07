"""Hydration port for graph-discovered Context candidates."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from app.memory.domain.contracts.context_recall_contracts import ContextRecallFilter
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextRecord,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextGraphHydratedCandidate:
    """Canonical Context and representative persisted chunk for one graph candidate."""

    note_id: str
    context: ContextRecord
    chunk: ContextChunkRecord


class IContextGraphCandidateHydrator(ABC):
    """Hydrate graph note identities without owning graph selection or ranking."""

    @abstractmethod
    async def hydrate(
        self,
        note_ids: tuple[str, ...],
        recall_filter: ContextRecallFilter,
    ) -> tuple[ContextGraphHydratedCandidate, ...]:
        """Hydrate eligible graph candidates in caller order.

        Args:
            note_ids: Bounded selected Obsidian note identities.
            recall_filter: Existing Context recall visibility and scope boundary.

        Returns:
            Available eligible Context/chunk pairs restored in caller order.
        """

    async def visible_note_ids(
        self,
        note_ids: Sequence[str],
        recall_filter: ContextRecallFilter,
    ) -> frozenset[str]:
        """Return the subset of note IDs visible under the active recall filter.

        Args:
            note_ids: Candidate Obsidian note identities to verify.
            recall_filter: Existing Context recall visibility and scope boundary.

        Returns:
            Frozen set of note identities allowed by the recall filter.
        """
        unique_ids = tuple(dict.fromkeys(note_ids))
        if not unique_ids:
            return frozenset()
        visible: set[str] = set()
        for offset in range(0, len(unique_ids), 8):
            hydrated = await self.hydrate(
                note_ids=unique_ids[offset : offset + 8],
                recall_filter=recall_filter,
            )
            visible.update(item.note_id for item in hydrated)
        return frozenset(visible)
