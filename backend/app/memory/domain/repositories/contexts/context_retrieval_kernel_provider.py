"""Deterministic compute port for Context retrieval ranking."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from app.memory.domain.entities.context_read_models import ContextSearchMatch


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextRetrievalFusionTrace:
    """Deterministic statistics from one native Hybrid fusion execution."""

    fts_input_count: int
    vector_input_count: int
    fts_unique_count: int
    vector_unique_count: int
    fts_duplicate_count: int
    vector_duplicate_count: int
    fused_candidate_count: int
    cross_lane_count: int
    returned_count: int
    representative_fts_count: int
    representative_vector_count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextRetrievalMergeTraceResult:
    """Hybrid matches paired with the native fusion diagnostics that produced them."""

    matches: tuple[ContextSearchMatch, ...]
    trace: ContextRetrievalFusionTrace


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextStitchCandidateInput:
    """Byte sizes and section-continuity flags for one seed chunk and its ±1 neighbors."""

    seed_bytes: int
    prev_bytes: int | None = None
    next_bytes: int | None = None
    prev_same_heading: bool = False
    next_same_heading: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextStitchCandidatePlan:
    """Deterministic native stitching decision for one candidate context."""

    include_prev: bool
    include_seed: bool
    include_next: bool


class IContextRetrievalKernelProvider(ABC):
    """Own deterministic candidate sizing, lane fusion, and best-match ranking."""

    @property
    @abstractmethod
    def authority(self) -> str:
        """Return the runtime compute authority identifier.

        Returns:
            Stable runtime authority identifier used for provenance checks.
        """

    @abstractmethod
    def hybrid_candidate_limit(self, limit: int) -> int:
        """Return the bounded candidate count gathered per Hybrid lane.

        Args:
            limit: Requested final result count.

        Returns:
            Bounded over-fetch count used before Hybrid fusion.
        """

    @abstractmethod
    def merge(
        self,
        fts_matches: list[ContextSearchMatch],
        vector_matches: list[ContextSearchMatch],
        limit: int,
    ) -> list[ContextSearchMatch]:
        """Return hybrid-ranked Context matches.

        Args:
            fts_matches: Already-filtered FTS lane in source rank order.
            vector_matches: Already-filtered vector lane in source rank order.
            limit: Maximum final result count.

        Returns:
            Hybrid-ranked Context matches mapped to the existing read model.
        """

    @abstractmethod
    def merge_with_trace(
        self,
        fts_matches: list[ContextSearchMatch],
        vector_matches: list[ContextSearchMatch],
        limit: int,
    ) -> ContextRetrievalMergeTraceResult:
        """Return hybrid-ranked matches and deterministic native fusion diagnostics.

        Args:
            fts_matches: Already-filtered FTS lane in source rank order.
            vector_matches: Already-filtered vector lane in source rank order.
            limit: Maximum final result count.

        Returns:
            Hybrid-ranked matches paired with native fusion diagnostics.
        """

    @abstractmethod
    def rank_best(
        self,
        matches: list[ContextSearchMatch],
        limit: int,
    ) -> list[ContextSearchMatch]:
        """Keep the best chunk per Context and return stable score ranking.

        Args:
            matches: Candidate matches from one or more retrieval sources.
            limit: Maximum returned Context count.

        Returns:
            Highest-scoring match per Context in deterministic order.
        """

    @abstractmethod
    def plan_stitched_chunks(
        self,
        candidates: Sequence[ContextStitchCandidateInput],
        byte_budget: int,
        record_budget: int,
        max_chunks_per_context: int = 3,
        max_context_byte_share_pct: int = 40,
    ) -> tuple[ContextStitchCandidatePlan, ...]:
        """Plan deterministic ±1 chunk stitching under brief byte and record budgets.

        Args:
            candidates: Ordered candidate byte measurements and heading continuity flags.
            byte_budget: Total UTF-8 byte budget for the rendered brief.
            record_budget: Maximum number of delivered contexts.
            max_chunks_per_context: Maximum chunks stitched per context.
            max_context_byte_share_pct: Maximum share of byte_budget one context may claim.

        Returns:
            Deterministic include flags for each candidate in input order.
        """
