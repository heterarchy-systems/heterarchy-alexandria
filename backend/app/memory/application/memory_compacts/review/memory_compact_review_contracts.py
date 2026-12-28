"""Structured contracts returned by deterministic Memory Compact review."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from app.memory.domain.entities.memory_compact import (
    MemoryCompact,
    MemoryCompactSourceRef,
)
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryCompactReviewVerdict,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryCompactSourceObservation:
    """Observed current evidence state for one compact source ref."""

    source_id: str
    detail_path: str | None
    current_source_hash: str | None
    available: bool = True
    unavailable_reason: str | None
    source_revision: str | None
    source_scope: str | None
    source_visibility: str | None

    @classmethod
    def unavailable(
        cls, source: MemoryCompactSourceRef, reason: str = "source_unavailable"
    ) -> MemoryCompactSourceObservation:
        """Reject a missing source without inventing revision or access evidence."""
        return cls(
            source_id=source.source_id,
            detail_path=source.detail_path,
            available=False,
            unavailable_reason=reason,
            current_source_hash=None,
            source_revision=None,
            source_scope=None,
            source_visibility=None,
        )


type MemoryCompactFreshnessReader = Callable[[MemoryCompact], Awaitable[str | None]]


# protocol-contract: structural-seam
class MemoryCompactSourceReader(Protocol):
    """Keep canonical source reads and compact freshness under one owner."""

    async def observations(
        self,
        compact: MemoryCompact,
    ) -> tuple[MemoryCompactSourceObservation, ...]: ...

    async def current_freshness(
        self,
        compact: MemoryCompact,
    ) -> str | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryCompactRubricScore:
    """Single rubric item score for a Memory Compact review."""

    code: str
    label: str
    score: int
    required: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryCompactReviewResult:
    """Structured quality review result for a Memory Compact."""

    compact_id: str
    verdict: MemoryCompactReviewVerdict
    total_score: int
    max_score: int
    scores: tuple[MemoryCompactRubricScore, ...]
    source_observations: tuple[MemoryCompactSourceObservation, ...]
    missing_refs: tuple[str, ...] = ()
    contradictions: tuple[str, ...] = ()
    stale_reasons: tuple[str, ...] = ()
    recommended_actions: tuple[str, ...] = ()
    review_hash: str = ""
