"""Stable Memory Compact application facade."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from datetime import datetime

from app.memory.application.memory_compacts.lifecycle.memory_compact_creation_service import (
    MemoryCompactCreationService,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_lifecycle_service import (
    MemoryCompactLifecycleService,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_query_service import (
    MemoryCompactQueryService,
)
from app.memory.application.memory_compacts.review.memory_compact_review_contracts import (
    MemoryCompactReviewResult,
    MemoryCompactSourceReader,
)
from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.memory.domain.repositories.memory_compacts.memory_compact_repository import (
    IMemoryCompactRepository,
)
from app.memory.domain.repositories.memory_compacts.memory_compact_repository_contracts import (
    MemoryCompactCreate,
)
from app.shared.exceptions.memory_compact_exceptions import MemoryCompactValidationError


class _MemoryCompactReadFacade:
    """Provide read, pagination, and creation-guard delegation for Memory Compacts."""

    _query_service: MemoryCompactQueryService
    _repository: IMemoryCompactRepository

    def creation_guard(self) -> AbstractAsyncContextManager[None]:
        """Serialize a full application-level check-and-create section.

        Callers that must read lineage state before creating (the resume
        package seal) hold this guard around the whole read-select-create-
        supersede sequence; the inner compact creation re-enters the same
        task-local lock acquisition instead of deadlocking.

        Returns:
            Async context manager backed by the cross-process creation lock.
        """
        return self._repository.creation_guard()

    async def get(self, compact_id: str) -> MemoryCompact:
        """Read one Memory Compact by id."""
        return await self._query_service.get(compact_id)

    async def list_compacts(
        self,
        project: str | None,
        status: MemoryCompactStatus | None,
        covered_after: datetime | None,
        covered_before: datetime | None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[MemoryCompact], int]:
        """List Memory Compacts."""
        return await self._query_service.list_compacts(
            project=project,
            status=status,
            covered_after=covered_after,
            covered_before=covered_before,
            limit=limit,
            offset=offset,
        )

    async def current(self, project: str | None) -> MemoryCompact:
        """Read the current compact for a project.

        Args:
            project: Optional project filter; None addresses the default project.
        """
        return await self._query_service.current(project=project)


class MemoryCompactService(_MemoryCompactReadFacade):
    """Expose the stable Memory Compact API over focused use-case services.

    Creation policy, duplicate signatures, read pagination, lifecycle mutation,
    and rubric review are delegated to focused collaborators. The facade keeps the
    public methods because HTTP, MCP, CLI, and operations consume this single
    application contract.
    """

    def __init__(
        self,
        repository: IMemoryCompactRepository,
        source_reader: MemoryCompactSourceReader,
    ) -> None:
        self._query_service = MemoryCompactQueryService(repository)
        self._creation_service = MemoryCompactCreationService(
            repository,
            source_reader=source_reader,
        )
        self._lifecycle_service = MemoryCompactLifecycleService(
            repository=repository,
            query_service=self._query_service,
            source_reader=source_reader,
        )
        self._repository = repository

    async def create(self, payload: MemoryCompactCreate) -> MemoryCompact:
        """Create a compact and enforce lifecycle invariants."""
        return await self._creation_service.create(payload)

    async def edit_draft(
        self, compact_id: str, markdown_body: str, expected_state_hash: str
    ) -> MemoryCompact:
        """Edit the final draft body through its canonical owner and exact fence.

        Args:
            expected_state_hash: State digest from the previous draft read.

        Returns:
            Draft requiring a fresh review before promotion.

        Raises:
            MemoryCompactValidationError: If `markdown_body` is blank.
        """
        if not markdown_body.strip():
            raise MemoryCompactValidationError("Draft body must not be empty")
        return await self._repository.edit_draft(
            compact_id, markdown_body, expected_state_hash
        )

    async def mark_current(
        self,
        compact_id: str,
        expected_review_hash: str,
    ) -> MemoryCompact:
        """Mark one compact as current."""
        return await self._lifecycle_service.mark_current(
            compact_id,
            expected_review_hash=expected_review_hash,
        )

    async def current_review(
        self,
        project: str | None,
    ) -> tuple[MemoryCompact, MemoryCompactReviewResult]:
        """Read one CURRENT compact with its bounded freshness review."""
        return await self._lifecycle_service.current_review(project=project)

    async def review(
        self,
        compact_id: str,
    ) -> MemoryCompactReviewResult:
        """Review one Memory Compact against the quality rubric."""
        return await self._lifecycle_service.review(compact_id)
