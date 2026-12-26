"""Memory Compact lifecycle mutation and rubric review service."""

from __future__ import annotations

from datetime import UTC, datetime

from app.memory.application.memory_compacts.lifecycle.memory_compact_policy import (
    ensure_current_sources_publishable,
    ensure_review_passes,
    missing_current_sections,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_query_service import (
    MemoryCompactQueryService,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_signature import (
    body_hash,
    compact_state_hash,
    reviewed_compact_hash,
)
from app.memory.application.memory_compacts.review.memory_compact_review_contracts import (
    MemoryCompactReviewResult,
    MemoryCompactSourceReader,
)
from app.memory.application.memory_compacts.review.memory_compact_source_reader import (
    review_current_sources,
)
from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.domain.repositories.memory_compacts.memory_compact_lifecycle_repository import (
    CompactPromotionReceipt,
)
from app.memory.domain.repositories.memory_compacts.memory_compact_repository import (
    IMemoryCompactRepository,
)
from app.shared.exceptions.memory_compact_exceptions import (
    MemoryCompactReviewConflictError,
    MemoryCompactValidationError,
)


class MemoryCompactLifecycleService:
    """Promote and review durable Memory Compacts."""

    def __init__(
        self,
        repository: IMemoryCompactRepository,
        query_service: MemoryCompactQueryService,
        source_reader: MemoryCompactSourceReader,
    ) -> None:
        self._repository = repository
        self._query_service = query_service
        self._source_reader = source_reader

    async def mark_current(
        self,
        compact_id: str,
        expected_review_hash: str,
    ) -> MemoryCompact:
        """Review and mark one compact as current behind its admitted review receipt.

        Raises:
            MemoryCompactValidationError: If source refs or required sections are missing.
            MemoryCompactReviewConflictError: If review or source evidence drifted from the expected review receipt hash.
        """
        if len(expected_review_hash) != 64 or any(
            ch not in "0123456789abcdef" for ch in expected_review_hash
        ):
            raise MemoryCompactValidationError(
                "expected_review_hash must be a 64-character lowercase hex digest"
            )
        async with self._repository.creation_guard():
            compact = await self._query_service.get(compact_id)
            if not compact.source_refs:
                raise MemoryCompactValidationError(
                    "Current memory compact requires source refs"
                )
            missing_sections = missing_current_sections(compact.markdown_body)
            if missing_sections:
                raise MemoryCompactValidationError(
                    "Current memory compact missing required sections: "
                    + ", ".join(missing_sections)
                )
            review = await review_current_sources(
                compact=compact, source_reader=self._source_reader
            )
            source_observations = review.source_observations
            try:
                ensure_current_sources_publishable(source_observations)
                ensure_review_passes(review)
            except MemoryCompactValidationError as exc:
                raise MemoryCompactReviewConflictError(
                    "MEMORY_COMPACT_REVIEW_CONFLICT: current source evidence "
                    "changed or became unavailable after review; re-review "
                    "before applying"
                ) from exc
            review_hash = reviewed_compact_hash(
                compact,
                verdict=review.verdict.value,
                total_score=review.total_score,
                max_score=review.max_score,
                source_observations=source_observations,
            )
            if expected_review_hash != review_hash:
                raise MemoryCompactReviewConflictError(
                    "MEMORY_COMPACT_REVIEW_CONFLICT: the compact body, source "
                    "evidence, or review drifted from the admitted receipt; "
                    "re-review before applying"
                )
            return await self._repository.mark_current(
                compact_id,
                CompactPromotionReceipt(
                    review_verdict=review.verdict,
                    review_score=review.total_score,
                    review_max_score=review.max_score,
                    reviewed_at=datetime.now(UTC),
                    expected_state_hash=compact_state_hash(compact),
                    reviewed_body_hash=body_hash(compact.markdown_body),
                    review_receipt_hash=review_hash,
                ),
            )

    async def current_review(
        self,
        project: str | None,
    ) -> tuple[MemoryCompact, MemoryCompactReviewResult]:
        """Review an immutable snapshot without acquiring a promotion lock on reads."""
        compact = await self._query_service.current(project=project)
        return compact, await review_current_sources(
            compact=compact, source_reader=self._source_reader
        )

    async def review(
        self,
        compact_id: str,
    ) -> MemoryCompactReviewResult:
        """Review one Memory Compact against the quality rubric."""
        async with self._repository.creation_guard():
            compact = await self._query_service.get(compact_id)
            return await review_current_sources(
                compact=compact, source_reader=self._source_reader
            )
