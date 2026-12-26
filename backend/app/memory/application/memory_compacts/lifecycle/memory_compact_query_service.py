"""Memory Compact read and pagination service."""

from __future__ import annotations

from datetime import datetime

from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.memory.domain.repositories.memory_compacts.memory_compact_query_repository import (
    IMemoryCompactQueryRepository,
)
from app.shared.exceptions.memory_compact_exceptions import MemoryCompactNotFoundError
from app.shared.types.types_convert_utils import enum_value


class MemoryCompactQueryService:
    """Read and page durable Memory Compact artifacts."""

    def __init__(self, repository: IMemoryCompactQueryRepository) -> None:
        self._repository = repository

    async def get(self, compact_id: str) -> MemoryCompact:
        """Read one Memory Compact by id.

        Raises:
            MemoryCompactNotFoundError: If no compact exists for `compact_id`.
        """
        compact = await self._repository.get(compact_id)
        if compact is None:
            raise MemoryCompactNotFoundError(f"Memory compact not found: {compact_id}")
        return compact

    async def list_compacts(
        self,
        project: str | None,
        status: MemoryCompactStatus | None,
        covered_after: datetime | None,
        covered_before: datetime | None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[MemoryCompact], int]:
        """List Memory Compacts with bounded pagination."""
        if status is not None:
            status = enum_value(status, MemoryCompactStatus, "status")
        return await self._repository.list_compacts(
            project=project,
            status=status,
            covered_after=covered_after,
            covered_before=covered_before,
            limit=min(max(limit, 1), 200),
            offset=max(offset, 0),
        )

    async def current(self, project: str | None) -> MemoryCompact:
        """Read the current compact for a project.

        Args:
            project: Optional project filter; None addresses the default project.

        Raises:
            MemoryCompactNotFoundError: If no CURRENT compact exists for `project`.
        """
        compact = await self._repository.current(project=project)
        if compact is None:
            label = "default project" if project is None else project
            raise MemoryCompactNotFoundError(
                f"Current memory compact not found: {label}"
            )
        return compact
