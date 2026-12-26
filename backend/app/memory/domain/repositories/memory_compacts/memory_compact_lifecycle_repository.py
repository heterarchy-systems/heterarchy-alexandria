"""Lifecycle persistence port for Memory Compact artifacts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactReviewVerdict


@dataclass(frozen=True, slots=True, kw_only=True)
class CompactPromotionReceipt:
    """Required non-null review evidence and CAS state fence for CURRENT promotion."""

    review_verdict: MemoryCompactReviewVerdict
    review_score: int
    review_max_score: int
    reviewed_at: datetime
    expected_state_hash: str
    reviewed_body_hash: str
    review_receipt_hash: str


class IMemoryCompactLifecycleRepository(ABC):
    """Edit drafts and promote Memory Compact artifacts."""

    async def edit_draft(
        self, compact_id: str, markdown_body: str, expected_state_hash: str
    ) -> MemoryCompact:
        """Replace a DRAFT body behind its exact snapshot fence.

        Args:
            expected_state_hash: Last observed draft state digest.
        """
        raise NotImplementedError("Draft editing is not supported by this source owner")

    @abstractmethod
    async def mark_current(
        self,
        compact_id: str,
        receipt: CompactPromotionReceipt,
    ) -> MemoryCompact:
        """Mark one compact current and supersede previous current."""
