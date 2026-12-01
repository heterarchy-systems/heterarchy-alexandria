"""Strict mappings from validated DLQ archive schemas to domain evidence."""

from datetime import datetime

from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterEntry,
    MaintenanceJobAttempt,
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)

from .archive_schemas import (
    ArchivedJobSchema,
    ArchivedRequestSchema,
    MaintenanceDlqArchiveSchema,
)


def entry_from_archive(
    archive: MaintenanceDlqArchiveSchema,
) -> MaintenanceDeadLetterEntry:
    """Map the archived dead-letter entry to its retired domain form."""
    return MaintenanceDeadLetterEntry(
        entry_id=archive.entry_id,
        job_id=archive.job_id,
        kind=MaintenanceJobKind(archive.kind),
        attempts=archive.attempts,
        failed_at=datetime.fromisoformat(archive.failed_at),
        error_summary=archive.error_summary,
        source_stream_id=archive.source_stream_id,
        lifecycle="RETIRED",
        attempt_history=tuple(
            MaintenanceJobAttempt(
                attempt=item.attempt,
                status=item.status,
                occurred_at=datetime.fromisoformat(item.occurred_at),
                error_summary=item.error_summary,
            )
            for item in archive.attempt_history
        ),
    )


def request_from_archive(
    request: ArchivedRequestSchema | None,
) -> MaintenanceJobRequest | None:
    """Map an archived source request, preserving its absence."""
    if request is None:
        return None
    return MaintenanceJobRequest(
        kind=MaintenanceJobKind(request.kind),
        requested_by=request.requested_by,
        source_id=request.source_id,
        limit=request.limit,
        force=request.force,
    )


def job_from_archive(job: ArchivedJobSchema | None) -> MaintenanceJobSnapshot | None:
    """Map an archived job snapshot, preserving its absence."""
    if job is None:
        return None
    return MaintenanceJobSnapshot(
        job_id=job.job_id,
        kind=MaintenanceJobKind(job.kind),
        status=MaintenanceJobStatus(job.status),
        requested_by=job.requested_by,
        source_id=job.source_id,
        limit=job.limit,
        force=job.force,
        attempts=job.attempts,
        submitted_at=datetime.fromisoformat(job.submitted_at),
        started_at=_optional_datetime(job.started_at),
        finished_at=_optional_datetime(job.finished_at),
        stream_id=job.stream_id,
        error_summary=job.error_summary,
    )


def _optional_datetime(value: str | None) -> datetime | None:
    """Parse one nullable archived timestamp."""
    return None if value is None else datetime.fromisoformat(value)
