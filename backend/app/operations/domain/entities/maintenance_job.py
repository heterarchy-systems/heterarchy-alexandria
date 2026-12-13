"""Internal typed domain contracts for durable PostgreSQL maintenance jobs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class MaintenanceJobRequest:
    """Validated request passed from an external boundary to the queue."""

    kind: MaintenanceJobKind
    requested_by: str
    source_id: str
    limit: int
    force: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class EmbeddingReindexJobResult:
    """Bounded result payload produced by one embedding reindex batch."""

    scanned: int
    updated: int
    skipped: int
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True, kw_only=True)
class MaintenanceJobSnapshot:
    """Operator-visible lifecycle snapshot for one durable maintenance job."""

    job_id: str
    kind: MaintenanceJobKind
    status: MaintenanceJobStatus
    requested_by: str
    source_id: str
    limit: int
    force: bool
    attempts: int
    max_attempts: int
    submitted_at: datetime
    available_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    deduplicated: bool = False
    error_summary: str | None = None
    result: EmbeddingReindexJobResult | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaimedMaintenanceJob:
    """Claimed job snapshot and fencing metadata after the claim commit closes."""

    job: MaintenanceJobSnapshot
    attempt: int
    lease_owner: str


@dataclass(frozen=True, slots=True, kw_only=True)
class MaintenanceQueueSnapshot:
    """Aggregate PostgreSQL maintenance queue counts across lifecycle states."""

    queued: int
    running: int
    retrying: int
    succeeded: int
    dead_letter: int
    pending: int


@dataclass(frozen=True, slots=True, kw_only=True)
class MaintenanceDeadLetterRetryResult:
    """Result of a dry-run preview or same-ID dead-letter retry transition."""

    job_id: str
    dry_run: bool
    retryable: bool
    status: MaintenanceJobStatus
    reason: str
    snapshot: MaintenanceJobSnapshot
