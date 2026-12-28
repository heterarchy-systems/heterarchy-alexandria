"""PostgreSQL durable maintenance job queue authority for submission and DLQ retry."""

from __future__ import annotations

import asyncio
import hashlib
import math
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterLifecycleConflictError,
    MaintenanceDeadLetterNotFoundError,
    MaintenanceJobSubmitter,
    MaintenanceQueueUnavailableError,
    MaintenanceSubmissionRateLimitError,
)
from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterRetryResult,
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.operations.infrastructure.maintenance_models import MaintenanceJobORM
from app.operations.infrastructure.postgres_maintenance_job_reader import (
    PostgresMaintenanceJobReader,
    row_to_maintenance_snapshot,
)
from app.platform.config.maintenance_config import MaintenanceQueueConfig
from app.shared.infrastructure.database import Database

__all__ = (
    "PostgresMaintenanceJobQueue",
    "row_to_maintenance_snapshot",
)

_ACTIVE_STATUSES: tuple[str, ...] = (
    MaintenanceJobStatus.QUEUED.value,
    MaintenanceJobStatus.RUNNING.value,
    MaintenanceJobStatus.RETRYING.value,
)
_AUTO_MUTATION_REQUESTED_BY = "auto-note-mutation"
_AUTO_MUTATION_COMMIT_DELAY = timedelta(milliseconds=250)
_AUTO_MUTATION_COALESCE_STATUSES: tuple[str, ...] = (
    MaintenanceJobStatus.QUEUED.value,
    MaintenanceJobStatus.RETRYING.value,
)


def _build_dedup_key(request: MaintenanceJobRequest) -> str:
    """Build a deterministic SHA-256 deduplication key for a job submission."""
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


async def _lock_and_get_database_time(
    session: AsyncSession,
    lock_key: str,
) -> datetime:
    result = await session.execute(
        text(
            "SELECT clock_timestamp() FROM pg_advisory_xact_lock(hashtext(:lock_key))"
        ),
        {"lock_key": lock_key},
    )
    return result.scalar_one()


class PostgresMaintenanceJobQueue(
    PostgresMaintenanceJobReader, MaintenanceJobSubmitter
):
    """PostgreSQL-backed queue authority for submission, status reads, and DLQ retry."""

    def __init__(
        self,
        database: Database,
        config: MaintenanceQueueConfig,
    ) -> None:
        """Bind the PostgreSQL database coordinator and queue configuration.

        Args:
            database: Shared PostgreSQL database coordinator.
        """
        super().__init__(database=database)
        self._config = config
        self._wakeup_event = asyncio.Event()

    @property
    def wakeup_event(self) -> asyncio.Event:
        """Return the worker wakeup signal triggered on enqueue and retry."""
        return self._wakeup_event

    async def enqueue(self, request: MaintenanceJobRequest) -> MaintenanceJobSnapshot:
        """Submit one deduplicated and rate-limited maintenance job.

        Raises:
            MaintenanceSubmissionRateLimitError: When requester exceeds window budget.
            MaintenanceQueueUnavailableError: When PostgreSQL persistence fails.
        """
        dedup = _build_dedup_key(request)
        rate_lock_key = f"maint-rate:{request.kind.value}:{request.requested_by}"
        try:
            async with (
                self._database.session_factory()() as session,
                session.begin(),
            ):
                now = await _lock_and_get_database_time(session, dedup)
                cooldown_cutoff = now - timedelta(
                    seconds=self._config.dedup_cooldown_seconds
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

                now = await _lock_and_get_database_time(session, rate_lock_key)
                window_cutoff = now - timedelta(
                    seconds=self._config.submission_window_seconds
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
                submitted_in_window = rate_row[0]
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

                row = self._queued_row(request, dedup, now=now, available_at=now)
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

    def _queued_row(
        self,
        request: MaintenanceJobRequest,
        dedup: str,
        now: datetime,
        available_at: datetime,
    ) -> MaintenanceJobORM:
        return MaintenanceJobORM(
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
            available_at=available_at,
            lease_owner=None,
            lease_expires_at=None,
            started_at=None,
            finished_at=None,
            result_json=None,
            last_error=None,
            created_at=now,
            updated_at=now,
        )

    async def enqueue_auto_embedding_reindex(self) -> MaintenanceJobSnapshot:
        """Enqueue a coalesced follow-up embedding job after a canonical note write.

        Coalesces bursts of concurrent mutations into one waiting ``QUEUED`` or
        ``RETRYING`` row while ensuring mutations arriving during ``RUNNING`` or
        immediately after ``SUCCEEDED`` always schedule one follow-up pass.

        Raises:
            MaintenanceQueueUnavailableError: When PostgreSQL persistence fails.
        """
        request = MaintenanceJobRequest(
            kind=MaintenanceJobKind.EMBEDDING_REINDEX,
            requested_by=_AUTO_MUTATION_REQUESTED_BY,
            source_id="obsidian_vault",
            limit=self._config.batch_limit,
            force=False,
        )
        dedup = _build_dedup_key(request)
        try:
            async with (
                self._database.session_factory()() as session,
                session.begin(),
            ):
                now = await _lock_and_get_database_time(session, dedup)
                existing = await session.scalar(
                    select(MaintenanceJobORM)
                    .where(
                        MaintenanceJobORM.dedup_key == dedup,
                        MaintenanceJobORM.status.in_(_AUTO_MUTATION_COALESCE_STATUSES),
                    )
                    .order_by(MaintenanceJobORM.created_at.desc())
                    .limit(1)
                )
                if existing is not None:
                    snapshot = row_to_maintenance_snapshot(existing, deduplicated=True)
                else:
                    row = self._queued_row(
                        request,
                        dedup,
                        now=now,
                        available_at=now + _AUTO_MUTATION_COMMIT_DELAY,
                    )
                    session.add(row)
                    snapshot = row_to_maintenance_snapshot(row, deduplicated=False)
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL auto maintenance enqueue failed"
            ) from exc
        if snapshot.available_at <= now:
            self._wakeup_event.set()
        elif not snapshot.deduplicated:
            asyncio.get_running_loop().call_later(
                (snapshot.available_at - now).total_seconds(),
                self._wakeup_event.set,
            )
        return snapshot

    async def retry_dead_letter(
        self,
        job_id: str,
        *,
        dry_run: bool,
        reason: str,
    ) -> MaintenanceDeadLetterRetryResult:
        """Preview or reset a DEAD_LETTER job back to QUEUED with attempt=0.

        Args:
            dry_run: Preview eligibility without mutating the row when True.

        Raises:
            MaintenanceDeadLetterNotFoundError: When job_id does not exist.
            MaintenanceDeadLetterLifecycleConflictError: When job is not DEAD_LETTER.
            MaintenanceQueueUnavailableError: When PostgreSQL update fails.
        """
        try:
            async with (
                self._database.session_factory()() as session,
                session.begin(),
            ):
                # Read the clock outside the locked query so time spent waiting counts.
                locked = (
                    select(MaintenanceJobORM)
                    .where(MaintenanceJobORM.job_id == job_id)
                    .with_for_update()
                    .cte("locked_job")
                    .prefix_with("MATERIALIZED")
                )
                result = await session.execute(
                    select(aliased(MaintenanceJobORM, locked), func.clock_timestamp())
                )
                found = result.one_or_none()
                if found is None:
                    raise MaintenanceDeadLetterNotFoundError(
                        f"Dead-letter job {job_id!r} was not found"
                    )
                row, now = found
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
