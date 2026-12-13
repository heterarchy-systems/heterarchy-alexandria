"""PostgreSQL durable maintenance job queue authority for submission and DLQ retry."""

from __future__ import annotations

import asyncio
import hashlib
import math
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterLifecycleConflictError,
    MaintenanceDeadLetterNotFoundError,
    MaintenanceJobSubmitter,
    MaintenanceQueueUnavailableError,
    MaintenanceSubmissionRateLimitError,
)
from app.operations.domain.entities.maintenance_job import (
    EmbeddingReindexJobResult,
    MaintenanceDeadLetterRetryResult,
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
    MaintenanceQueueSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.operations.infrastructure.maintenance_models import MaintenanceJobORM
from app.platform.config.maintenance_config import MaintenanceQueueConfig
from app.shared.infrastructure.database import Database
from app.shared.types.extra_types import JSONObject

_ACTIVE_STATUSES: tuple[str, ...] = (
    MaintenanceJobStatus.QUEUED.value,
    MaintenanceJobStatus.RUNNING.value,
    MaintenanceJobStatus.RETRYING.value,
)


def _build_dedup_key(request: MaintenanceJobRequest) -> str:
    """Build a deterministic SHA-256 deduplication key for a job submission.

    Args:
        request: Validated maintenance job submission request.

    Returns:
        Hex-encoded SHA-256 deduplication key.
    """
    material = "\x1f".join(
        (
            request.kind.value,
            request.requested_by,
            request.source_id,
            str(request.limit),
            "1" if request.force else "0",
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _decode_result_json(raw: JSONObject | None) -> EmbeddingReindexJobResult | None:
    """Decode persisted JSONB result metadata into a typed domain result.

    Args:
        raw: Persisted JSONB dictionary from maintenance_jobs.result_json.

    Returns:
        Decoded EmbeddingReindexJobResult, or None when absent or malformed.
    """
    if raw is None:
        return None
    scanned = raw.get("scanned")
    updated = raw.get("updated")
    skipped = raw.get("skipped")
    warnings_raw = raw.get("warnings", [])
    if (
        not isinstance(scanned, int)
        or isinstance(scanned, bool)
        or not isinstance(updated, int)
        or isinstance(updated, bool)
        or not isinstance(skipped, int)
        or isinstance(skipped, bool)
        or not isinstance(warnings_raw, list)
    ):
        return None
    warnings = tuple(item for item in warnings_raw if isinstance(item, str))
    return EmbeddingReindexJobResult(
        scanned=scanned,
        updated=updated,
        skipped=skipped,
        warnings=warnings,
    )


def row_to_maintenance_snapshot(
    row: MaintenanceJobORM,
    *,
    deduplicated: bool = False,
) -> MaintenanceJobSnapshot:
    """Convert an ORM maintenance job row into an immutable domain snapshot.

    Args:
        row: SQLAlchemy ORM row read inside an active session.
        deduplicated: Whether this snapshot matched an existing deduplicated job.

    Returns:
        Immutable maintenance job snapshot.
    """
    return MaintenanceJobSnapshot(
        job_id=row.job_id,
        kind=MaintenanceJobKind(row.kind),
        status=MaintenanceJobStatus(row.status),
        requested_by=row.requested_by,
        source_id=row.source_id,
        limit=row.batch_limit,
        force=row.force,
        attempts=row.attempt,
        max_attempts=row.max_attempts,
        submitted_at=row.created_at,
        available_at=row.available_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        deduplicated=deduplicated,
        error_summary=row.last_error,
        result=_decode_result_json(row.result_json),
    )


class PostgresMaintenanceJobQueue(MaintenanceJobSubmitter):
    """PostgreSQL-backed queue authority for submission, status reads, and DLQ retry."""

    def __init__(
        self,
        database: Database,
        config: MaintenanceQueueConfig,
        wakeup_event: asyncio.Event | None = None,
    ) -> None:
        """Bind the PostgreSQL database coordinator and queue configuration.

        Args:
            database: Shared PostgreSQL database coordinator.
            config: Validated maintenance queue settings.
            wakeup_event: Optional shared asyncio event to nudge in-process workers.
        """
        self._database = database
        self._config = config
        self._wakeup_event = (
            wakeup_event if wakeup_event is not None else asyncio.Event()
        )

    @property
    def wakeup_event(self) -> asyncio.Event:
        """Return the worker wakeup signal triggered on enqueue and retry."""
        return self._wakeup_event

    async def enqueue(self, request: MaintenanceJobRequest) -> MaintenanceJobSnapshot:
        """Submit one deduplicated and rate-limited maintenance job.

        Args:
            request: Validated immutable maintenance job submission.

        Returns:
            Queued or deduplicated maintenance job snapshot.

        Raises:
            MaintenanceSubmissionRateLimitError: When requester exceeds window budget.
            MaintenanceQueueUnavailableError: When PostgreSQL persistence fails.
        """
        dedup = _build_dedup_key(request)
        rate_lock_key = f"maint-rate:{request.kind.value}:{request.requested_by}"
        now = datetime.now(UTC)
        cooldown_cutoff = now - timedelta(seconds=self._config.dedup_cooldown_seconds)
        window_cutoff = now - timedelta(seconds=self._config.submission_window_seconds)
        try:
            async with (
                self._database.session_factory()() as session,
                session.begin(),
            ):
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                    {"lock_key": dedup},
                )
                dedup_clause = (
                    or_(
                        MaintenanceJobORM.status.in_(_ACTIVE_STATUSES),
                        (
                            (
                                MaintenanceJobORM.status
                                == MaintenanceJobStatus.SUCCEEDED.value
                            )
                            & (MaintenanceJobORM.created_at >= cooldown_cutoff)
                        ),
                    )
                    if self._config.dedup_cooldown_seconds > 0
                    else MaintenanceJobORM.status.in_(_ACTIVE_STATUSES)
                )
                existing = await session.scalar(
                    select(MaintenanceJobORM)
                    .where(
                        MaintenanceJobORM.dedup_key == dedup,
                        dedup_clause,
                    )
                    .order_by(MaintenanceJobORM.created_at.desc())
                    .limit(1)
                )
                if existing is not None:
                    return row_to_maintenance_snapshot(existing, deduplicated=True)

                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:rate_key))"),
                    {"rate_key": rate_lock_key},
                )
                rate_row = (
                    await session.execute(
                        select(
                            func.count(MaintenanceJobORM.job_id),
                            func.min(MaintenanceJobORM.created_at),
                        ).where(
                            MaintenanceJobORM.kind == request.kind.value,
                            MaintenanceJobORM.requested_by == request.requested_by,
                            MaintenanceJobORM.created_at >= window_cutoff,
                        )
                    )
                ).one()
                submitted_in_window = int(rate_row[0] or 0)
                oldest_in_window: datetime | None = rate_row[1]
                if submitted_in_window >= self._config.submission_limit:
                    retry_after = self._config.submission_window_seconds
                    if oldest_in_window is not None:
                        expires_at = oldest_in_window + timedelta(
                            seconds=self._config.submission_window_seconds
                        )
                        remaining = math.ceil((expires_at - now).total_seconds())
                        retry_after = max(1, remaining)
                    raise MaintenanceSubmissionRateLimitError(retry_after)

                row = MaintenanceJobORM(
                    job_id=str(uuid.uuid4()),
                    kind=request.kind.value,
                    status=MaintenanceJobStatus.QUEUED.value,
                    requested_by=request.requested_by,
                    source_id=request.source_id,
                    dedup_key=dedup,
                    batch_limit=request.limit,
                    force=request.force,
                    attempt=0,
                    max_attempts=self._config.max_attempts,
                    available_at=now,
                    lease_owner=None,
                    lease_expires_at=None,
                    started_at=None,
                    finished_at=None,
                    result_json=None,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                snapshot = row_to_maintenance_snapshot(row, deduplicated=False)
        except MaintenanceSubmissionRateLimitError:
            raise
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL maintenance enqueue failed"
            ) from exc
        self._wakeup_event.set()
        return snapshot

    async def get(self, job_id: str) -> MaintenanceJobSnapshot | None:
        """Read one maintenance job snapshot by identifier.

        Args:
            job_id: Maintenance job identifier.

        Returns:
            Immutable job snapshot, or None when absent.

        Raises:
            MaintenanceQueueUnavailableError: When PostgreSQL lookup fails.
        """
        try:
            async with self._database.session_factory()() as session:
                row = await session.get(MaintenanceJobORM, job_id)
                if row is None:
                    return None
                return row_to_maintenance_snapshot(row)
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL maintenance status lookup failed"
            ) from exc

    async def get_many(
        self, job_ids: tuple[str, ...]
    ) -> tuple[MaintenanceJobSnapshot | None, ...]:
        """Read a bounded batch of jobs in exact request order.

        Args:
            job_ids: Between one and fifty job identifiers.

        Returns:
            Snapshots in request order with None for unknown IDs.

        Raises:
            ValueError: When job_ids is empty or exceeds fifty IDs.
            MaintenanceQueueUnavailableError: When PostgreSQL lookup fails.
        """
        if not job_ids or len(job_ids) > 50:
            raise ValueError("job_ids must contain between 1 and 50 identifiers")
        unique_ids = tuple(dict.fromkeys(job_ids))
        try:
            async with self._database.session_factory()() as session:
                rows = (
                    await session.scalars(
                        select(MaintenanceJobORM).where(
                            MaintenanceJobORM.job_id.in_(unique_ids)
                        )
                    )
                ).all()
                by_id = {row.job_id: row_to_maintenance_snapshot(row) for row in rows}
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL maintenance batch status lookup failed"
            ) from exc
        return tuple(by_id.get(job_id) for job_id in job_ids)

    async def queue_status(self) -> MaintenanceQueueSnapshot:
        """Read aggregate counts across all maintenance job statuses.

        Returns:
            Aggregate maintenance queue snapshot.

        Raises:
            MaintenanceQueueUnavailableError: When PostgreSQL query fails.
        """
        try:
            async with self._database.session_factory()() as session:
                rows = (
                    await session.execute(
                        select(
                            MaintenanceJobORM.status,
                            func.count(MaintenanceJobORM.job_id),
                        ).group_by(MaintenanceJobORM.status)
                    )
                ).all()
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL maintenance queue status lookup failed"
            ) from exc
        counts: dict[str, int] = {str(status_val): int(cnt) for status_val, cnt in rows}
        queued = counts.get(MaintenanceJobStatus.QUEUED.value, 0)
        running = counts.get(MaintenanceJobStatus.RUNNING.value, 0)
        retrying = counts.get(MaintenanceJobStatus.RETRYING.value, 0)
        succeeded = counts.get(MaintenanceJobStatus.SUCCEEDED.value, 0)
        dead_letter = counts.get(MaintenanceJobStatus.DEAD_LETTER.value, 0)
        return MaintenanceQueueSnapshot(
            queued=queued,
            running=running,
            retrying=retrying,
            succeeded=succeeded,
            dead_letter=dead_letter,
            pending=queued + running + retrying,
        )

    async def list_dead_letters(
        self, limit: int = 50
    ) -> tuple[MaintenanceJobSnapshot, ...]:
        """List newest DEAD_LETTER rows ordered by terminal timestamp.

        Args:
            limit: Maximum number of rows to return (clamped to 1..200).

        Returns:
            Newest-first dead-letter job snapshots.

        Raises:
            MaintenanceQueueUnavailableError: When PostgreSQL query fails.
        """
        bounded_limit = max(1, min(limit, 200))
        try:
            async with self._database.session_factory()() as session:
                rows = (
                    await session.scalars(
                        select(MaintenanceJobORM)
                        .where(
                            MaintenanceJobORM.status
                            == MaintenanceJobStatus.DEAD_LETTER.value
                        )
                        .order_by(
                            MaintenanceJobORM.finished_at.desc(),
                            MaintenanceJobORM.created_at.desc(),
                        )
                        .limit(bounded_limit)
                    )
                ).all()
                return tuple(row_to_maintenance_snapshot(row) for row in rows)
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL dead-letter listing failed"
            ) from exc

    async def retry_dead_letter(
        self,
        job_id: str,
        *,
        dry_run: bool,
        reason: str,
    ) -> MaintenanceDeadLetterRetryResult:
        """Preview or reset a DEAD_LETTER job back to QUEUED with attempt=0.

        Args:
            job_id: Target dead-letter job identifier.
            dry_run: Preview eligibility without mutating the row when True.
            reason: Nonblank operator retry rationale.

        Returns:
            Bounded retry preview or requeued snapshot result.

        Raises:
            MaintenanceDeadLetterNotFoundError: When job_id does not exist.
            MaintenanceDeadLetterLifecycleConflictError: When job is not DEAD_LETTER.
            MaintenanceQueueUnavailableError: When PostgreSQL update fails.
        """
        now = datetime.now(UTC)
        try:
            async with (
                self._database.session_factory()() as session,
                session.begin(),
            ):
                row = await session.scalar(
                    select(MaintenanceJobORM)
                    .where(MaintenanceJobORM.job_id == job_id)
                    .with_for_update()
                )
                if row is None:
                    raise MaintenanceDeadLetterNotFoundError(
                        f"Dead-letter job {job_id!r} was not found"
                    )
                if row.status != MaintenanceJobStatus.DEAD_LETTER.value:
                    raise MaintenanceDeadLetterLifecycleConflictError(
                        f"Maintenance job {job_id!r} has status {row.status}, not DEAD_LETTER"
                    )
                if dry_run:
                    snapshot = row_to_maintenance_snapshot(row)
                    return MaintenanceDeadLetterRetryResult(
                        job_id=job_id,
                        dry_run=True,
                        retryable=True,
                        status=MaintenanceJobStatus.DEAD_LETTER,
                        reason=reason,
                        snapshot=snapshot,
                    )
                row.status = MaintenanceJobStatus.QUEUED.value
                row.attempt = 0
                row.available_at = now
                row.lease_owner = None
                row.lease_expires_at = None
                row.started_at = None
                row.finished_at = None
                row.result_json = None
                row.last_error = None
                row.updated_at = now
                snapshot = row_to_maintenance_snapshot(row)
        except (
            MaintenanceDeadLetterNotFoundError,
            MaintenanceDeadLetterLifecycleConflictError,
        ):
            raise
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL dead-letter retry failed"
            ) from exc
        self._wakeup_event.set()
        return MaintenanceDeadLetterRetryResult(
            job_id=job_id,
            dry_run=False,
            retryable=True,
            status=MaintenanceJobStatus.QUEUED,
            reason=reason,
            snapshot=snapshot,
        )
