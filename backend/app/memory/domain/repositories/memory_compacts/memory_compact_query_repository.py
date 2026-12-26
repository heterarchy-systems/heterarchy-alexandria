"""Read persistence port for Memory Compact artifacts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus


class IMemoryCompactQueryRepository(ABC):
    """Read and page durable Memory Compact artifacts."""

    @abstractmethod
    async def get(self, compact_id: str) -> MemoryCompact | None:
        """Read one compact by id.

        Returns:
            Matching compact, or None when absent.
        """

    @abstractmethod
    async def list_compacts(
        self,
        project: str | None,
        status: MemoryCompactStatus | None,
        covered_after: datetime | None,
        covered_before: datetime | None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[MemoryCompact], int]:
        """List compacts and total count."""

    @abstractmethod
    async def current(self, project: str | None) -> MemoryCompact | None:
        """Read the current compact for a project.

        Args:
            project: Optional project filter; None addresses the default project.

        Returns:
            Current compact, or None when absent.
        """
