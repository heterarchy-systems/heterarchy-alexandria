"""HTTP schemas for PostgreSQL-backed durable maintenance jobs and dead letters."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import ConfigDict, Field, StringConstraints

from app.operations.domain.entities.maintenance_job import (
    EmbeddingReindexJobResult,
    MaintenanceDeadLetterRetryResult,
    MaintenanceJobSnapshot,
    MaintenanceQueueSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.shared.schemas.common_schemas import StrictSchemaModel


class MaintenanceJobsRequest(StrictSchemaModel):
    """Bounded batch lookup over existing maintenance job identities."""

    job_ids: Annotated[
        list[
            Annotated[
                str,
                StringConstraints(
                    strict=True, strip_whitespace=True, min_length=1, max_length=128
                ),
            ]
        ],
        Field(
            description="Job IDs to read in request order.", min_length=1, max_length=50
        ),
    ]


class EmbeddingReindexJobRequest(StrictSchemaModel):
    """Submit one bounded embedding reindex operation."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_default=True,
    )

    requested_by: Annotated[
        str,
        StringConstraints(strict=True, min_length=1, max_length=120),
        Field(description="Requester identity for this embedding reindex job."),
    ] = "manual"
    source_id: Annotated[
        str,
        StringConstraints(strict=True, min_length=1, max_length=200),
        Field(description="Source identifier used for deduplication."),
    ] = "manual"
    limit: Annotated[
        int,
        Field(
            description="Maximum chunks to process in this reindex batch.",
            ge=1,
            le=1000,
        ),
    ] = 250
    force: Annotated[
        bool,
        Field(description="Rebuild matching embeddings even when already current."),
    ] = False


class EmbeddingReindexJobResultResponse(StrictSchemaModel):
    """Bounded embedding batch result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scanned: Annotated[int, Field(description="Chunks scanned during reindex.")]
    updated: Annotated[int, Field(description="Chunks re-embedded during reindex.")]
    skipped: Annotated[int, Field(description="Chunks skipped because current.")]
    warnings: Annotated[
        tuple[str, ...],
        Field(description="Bounded warnings produced by the reindex batch."),
    ] = ()

    @classmethod
    def from_entity(
        cls,
        result: EmbeddingReindexJobResult,
    ) -> EmbeddingReindexJobResultResponse:
        """Build this schema from a domain entity.

        Args:
            result: Operation result to serialize.

        Returns:
            Schema populated from the domain entity.
        """
        return cls(
            scanned=result.scanned,
            updated=result.updated,
            skipped=result.skipped,
            warnings=result.warnings,
        )


class MaintenanceJobResponse(StrictSchemaModel):
    """Operator-visible durable maintenance job lifecycle state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: Annotated[str, Field(description="Maintenance job identifier.")]
    kind: Annotated[MaintenanceJobKind, Field(description="Maintenance job kind.")]
    status: Annotated[
        MaintenanceJobStatus,
        Field(description="Current lifecycle status."),
    ]
    requested_by: Annotated[str, Field(description="Original requester identity.")]
    source_id: Annotated[str, Field(description="Deduplication source identifier.")]
    limit: Annotated[int, Field(description="Configured batch chunk limit.")]
    force: Annotated[bool, Field(description="Whether forced rebuild was requested.")]
    attempts: Annotated[int, Field(description="Execution attempts consumed so far.")]
    max_attempts: Annotated[int, Field(description="Configured maximum attempts.")]
    submitted_at: Annotated[datetime, Field(description="UTC submission timestamp.")]
    available_at: Annotated[
        datetime, Field(description="UTC timestamp when eligible to claim.")
    ]
    started_at: Annotated[
        datetime | None,
        Field(description="UTC timestamp of first execution start."),
    ] = None
    finished_at: Annotated[
        datetime | None,
        Field(description="UTC timestamp of terminal completion or dead-lettering."),
    ] = None
    deduplicated: Annotated[
        bool, Field(description="Whether submission matched an active/recent job.")
    ] = False
    error_summary: Annotated[
        str | None,
        Field(description="Last execution error summary when failed."),
    ] = None
    result: Annotated[
        EmbeddingReindexJobResultResponse | None,
        Field(description="Completed embedding batch result when SUCCEEDED."),
    ] = None

    @classmethod
    def from_entity(cls, snapshot: MaintenanceJobSnapshot) -> MaintenanceJobResponse:
        """Map an immutable domain snapshot to the HTTP response.

        Args:
            snapshot: Immutable maintenance job domain snapshot.

        Returns:
            Validated operator-visible maintenance job response model.
        """
        mapped_result = (
            None
            if snapshot.result is None
            else EmbeddingReindexJobResultResponse.from_entity(snapshot.result)
        )
        return cls(
            job_id=snapshot.job_id,
            kind=snapshot.kind,
            status=snapshot.status,
            requested_by=snapshot.requested_by,
            source_id=snapshot.source_id,
            limit=snapshot.limit,
            force=snapshot.force,
            attempts=snapshot.attempts,
            max_attempts=snapshot.max_attempts,
            submitted_at=snapshot.submitted_at,
            available_at=snapshot.available_at,
            started_at=snapshot.started_at,
            finished_at=snapshot.finished_at,
            deduplicated=snapshot.deduplicated,
            error_summary=snapshot.error_summary,
            result=mapped_result,
        )


class MaintenanceJobsResponse(StrictSchemaModel):
    """Batch progress, with absent snapshots distinguished from failed jobs."""

    jobs: Annotated[
        list[MaintenanceJobResponse], Field(description="Known jobs in request order.")
    ]
    missing_job_ids: Annotated[list[str], Field(description="Unknown job identities.")]


class MaintenanceQueueStatusResponse(StrictSchemaModel):
    """Aggregate PostgreSQL maintenance queue counts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    queued: Annotated[int, Field(description="Jobs currently in QUEUED state.")]
    running: Annotated[int, Field(description="Jobs currently in RUNNING state.")]
    retrying: Annotated[int, Field(description="Jobs currently in RETRYING state.")]
    succeeded: Annotated[int, Field(description="Jobs in SUCCEEDED state.")]
    dead_letter: Annotated[int, Field(description="Jobs in DEAD_LETTER state.")]
    pending: Annotated[
        int,
        Field(description="Total active jobs (queued + running + retrying)."),
    ]

    @classmethod
    def from_entity(
        cls,
        snapshot: MaintenanceQueueSnapshot,
    ) -> MaintenanceQueueStatusResponse:
        """Build this schema from a domain entity.

        Args:
            snapshot: Operational queue snapshot to serialize.

        Returns:
            Schema populated from the domain entity.
        """
        return cls(
            queued=snapshot.queued,
            running=snapshot.running,
            retrying=snapshot.retrying,
            succeeded=snapshot.succeeded,
            dead_letter=snapshot.dead_letter,
            pending=snapshot.pending,
        )


class MaintenanceDeadLetterListResponse(StrictSchemaModel):
    """Newest-first bounded DEAD_LETTER maintenance jobs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    entries: Annotated[
        tuple[MaintenanceJobResponse, ...],
        Field(description="Newest-first dead-letter maintenance job rows."),
    ] = ()


class MaintenanceDeadLetterRetryRequest(StrictSchemaModel):
    """Bounded same-ID dead-letter retry request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dry_run: Annotated[
        bool,
        Field(description="Preview retry eligibility without mutating queue state."),
    ] = False
    reason: Annotated[
        str,
        StringConstraints(
            strict=True, strip_whitespace=True, min_length=1, max_length=500
        ),
        Field(description="Operator reason for retry."),
    ] = "operator retry"


class MaintenanceDeadLetterRetryResponse(StrictSchemaModel):
    """Bounded retry result preserving the original job identity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: Annotated[str, Field(description="Target maintenance job ID.")]
    dry_run: Annotated[bool, Field(description="Whether the operation was a preview.")]
    retryable: Annotated[bool, Field(description="Whether same-ID retry is permitted.")]
    status: Annotated[
        MaintenanceJobStatus,
        Field(description="Resulting maintenance job status."),
    ]
    reason: Annotated[str, Field(description="Operator retry rationale.")]
    job: Annotated[
        MaintenanceJobResponse,
        Field(description="Current maintenance job snapshot."),
    ]

    @classmethod
    def from_entity(
        cls,
        result: MaintenanceDeadLetterRetryResult,
    ) -> MaintenanceDeadLetterRetryResponse:
        """Map a bounded retry result to the HTTP schema.

        Args:
            result: Domain retry preview or transition result.

        Returns:
            Validated HTTP response model.
        """
        return cls(
            job_id=result.job_id,
            dry_run=result.dry_run,
            retryable=result.retryable,
            status=result.status,
            reason=result.reason,
            job=MaintenanceJobResponse.from_entity(result.snapshot),
        )
