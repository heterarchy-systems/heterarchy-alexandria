"""Authoritative source evidence acquisition for Memory Compact review."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.memory.application.memory_compacts.review.memory_compact_review import (
    review_memory_compact,
)
from app.memory.application.memory_compacts.review.memory_compact_review_contracts import (
    MemoryCompactReviewResult,
    MemoryCompactSourceObservation,
    MemoryCompactSourceReader,
)
from app.memory.domain.entities.memory_compact import (
    MemoryCompact,
    MemoryCompactSourceRef,
)


async def read_current_source_observations(
    compact: MemoryCompact,
    source_reader: Callable[
        [MemoryCompactSourceRef], Awaitable[MemoryCompactSourceObservation]
    ],
) -> tuple[MemoryCompactSourceObservation, ...]:
    """Read every compact source through the owning source reader.

    Args:
        compact: Compact whose canonical source references must be checked.

    Raises:
        ValueError: When a reader returns evidence for a different source.
    """
    observations: list[MemoryCompactSourceObservation] = []
    for source_ref in compact.source_refs:
        try:
            observation = await source_reader(source_ref)
        except Exception as exc:
            observation = MemoryCompactSourceObservation(
                source_id=source_ref.source_id,
                detail_path=source_ref.detail_path,
                available=False,
                unavailable_reason=type(exc).__name__,
                current_source_hash=None,
                source_revision=None,
                source_scope=None,
                source_visibility=None,
            )
        if observation.source_id != source_ref.source_id:
            raise ValueError(
                "Memory Compact source reader returned a different source identity"
            )
        if (
            observation.detail_path is not None
            and observation.detail_path != source_ref.detail_path
        ):
            raise ValueError(
                "Memory Compact source reader returned a different source path"
            )
        observations.append(observation)
    return tuple(observations)


async def review_current_sources(
    compact: MemoryCompact,
    source_reader: MemoryCompactSourceReader,
) -> MemoryCompactReviewResult:
    """Check both declared source revisions and new decisions outside the source set."""
    observations = await source_reader.observations(compact)
    return review_memory_compact(
        compact=compact,
        source_observations=observations,
        coverage_warning=(
            await source_reader.current_freshness(compact)
            if all(item.available for item in observations)
            else None
        ),
    )


__all__ = ("read_current_source_observations", "review_current_sources")
