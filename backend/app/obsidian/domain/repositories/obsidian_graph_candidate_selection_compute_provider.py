"""Compute port for relevance-bounded graph candidate selection."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphCandidateSelectionResult,
    ObsidianGraphProjection,
    ObsidianGraphTraversalRequest,
)


class IObsidianGraphCandidateSelectionComputeProvider(ABC):
    """Select bounded graph candidates without owning graph persistence effects."""

    @abstractmethod
    def select_candidates(
        self,
        projection: ObsidianGraphProjection,
        requests: tuple[ObsidianGraphTraversalRequest, ...],
        primary_note_ids: tuple[str, ...],
        query: str,
        max_candidates: int,
        min_shared_trigrams: int,
    ) -> ObsidianGraphCandidateSelectionResult:
        """Traverse and select a small query-relevant graph candidate set.

        Args:
            min_shared_trigrams: Minimum shared normalized title/query trigrams.
        """
