"""PostgreSQL maintenance queue contracts and typed domain exceptions."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterRetryResult,
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
    MaintenanceQueueSnapshot,
)


class MaintenanceQueueUnavailableError(RuntimeError):
    """Raised when the PostgreSQL maintenance queue is disabled or unreachable."""


class MaintenanceSubmissionRateLimitError(RuntimeError):
    """Raised when a caller exceeds the configured submission budget."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("maintenance submission rate limit exceeded")
        self.retry_after_seconds = retry_after_seconds


class MaintenanceDeadLetterNotFoundError(RuntimeError):
    """Raised when a dead-letter job identifier does not exist."""


class MaintenanceDeadLetterLifecycleConflictError(RuntimeError):
    """Raised when a retry targets a job that is not in DEAD_LETTER state."""


class MaintenanceJobReader(ABC):
    """Inspect bounded maintenance job status, aggregate backlog, and dead letters."""

    @abstractmethod
    async def get(self, job_id: str) -> MaintenanceJobSnapshot | None:
        """Read one job snapshot by identifier.

        Returns:
            Immutable job snapshot, or None when the identifier is unknown.
        """

    @abstractmethod
    async def get_many(
        self, job_ids: tuple[str, ...]
    ) -> tuple[MaintenanceJobSnapshot | None, ...]:
        """Read a bounded batch in request order without spawning queue work.

        Returns:
            Snapshots in request order; absent identities remain None.
        """

    @abstractmethod
    async def queue_status(self) -> MaintenanceQueueSnapshot:
        """Read aggregate backlog and lifecycle counts."""

    @abstractmethod
    async def list_dead_letters(
        self, limit: int = 50
    ) -> tuple[MaintenanceJobSnapshot, ...]:
        """List newest DEAD_LETTER jobs without mutating queue state.

        Args:
            limit: Maximum number of dead-letter rows to return (1..200).
        """


class MaintenanceJobSubmitter(MaintenanceJobReader):
    """Submit jobs, inspect bounded status, and manage dead-letter retries."""

    @abstractmethod
    async def enqueue(self, request: MaintenanceJobRequest) -> MaintenanceJobSnapshot:
        """Submit one rate-limited and deduplicated maintenance job."""

    @abstractmethod
    async def enqueue_auto_embedding_reindex(self) -> MaintenanceJobSnapshot:
        """Enqueue one coalesced background embedding job after a note mutation."""

    @abstractmethod
    async def retry_dead_letter(
        self,
        job_id: str,
        *,
        dry_run: bool,
        reason: str,
    ) -> MaintenanceDeadLetterRetryResult:
        """Preview or reset a DEAD_LETTER job back to QUEUED with attempt=0.

        Args:
            dry_run: When True, validate retry eligibility without mutating the row.
        """
