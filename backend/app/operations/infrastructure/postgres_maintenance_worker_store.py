"""Short-transaction PostgreSQL SKIP LOCKED claim, lease renewal, and fence store."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.operations.application.maintenance_job_queue import (
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    ClaimedMaintenanceJob,
    EmbeddingReindexJobResult,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobStatus,
)
from app.operations.infrastructure.maintenance_models import MaintenanceJobORM
from app.operations.infrastructure.postgres_maintenance_job_queue import (
    row_to_maintenance_snapshot,
)
from app.platform.config.maintenance_config import MaintenanceQueueConfig
from app.shared.infrastructure.database import Database
from app.shared.types.extra_types import JSONObject

_CLAIMABLE_WAIT_STATUSES: tuple[str, ...] = (
    MaintenanceJobStatus.QUEUED.value,
    MaintenanceJobStatus.RETRYING.value,
)


class PostgresMaintenanceJobWorkerStore:
    """Short-transaction SKIP LOCKED claim, lease renewal, and fenced completion store."""

    def __init__(self, database: Database, config: MaintenanceQueueConfig) -> None:
        """Bind the PostgreSQL coordinator and worker lease/retry settings.

        Args:
            database: Shared PostgreSQL database coordinator.
            config: Validated maintenance queue settings.
        """
        self._database = database
        self._config = config

    async def claim_next(self, lease_owner: str) -> ClaimedMaintenanceJob | None:
        """Claim the oldest runnable or lease-expired job in a short transaction.

        Commits and closes the SQLAlchemy session before returning so zero DB
        connections are held open while the caller runs CPU-bound FastEmbed work.
        Expired RUNNING jobs that already exhausted max_attempts transition directly
        to DEAD_LETTER and the loop continues scanning.

        Args:
            lease_owner: Unique identifier of the claiming worker loop.

        Returns:
            Claimed job and attempt fence, or None when no runnable job exists.

        Raises:
            MaintenanceQueueUnavailableError: When PostgreSQL claim fails.
        """
        try:
            while True:
                now = datetime.now(UTC)
                async with (
                    self._database.session_factory()() as session,
                    session.begin(),
                ):
                    row = await session.scalar(
                        select(MaintenanceJobORM)
                        .where(
                            or_(
                                (
                                    MaintenanceJobORM.status.in_(
                                        _CLAIMABLE_WAIT_STATUSES
                                    )
                                    & (MaintenanceJobORM.available_at <= now)
                                ),
                                (
                                    (
                                        MaintenanceJobORM.status
                                        == MaintenanceJobStatus.RUNNING.value
                                    )
                                    & (MaintenanceJobORM.lease_expires_at <= now)
                                ),
                            )
                        )
                        .order_by(MaintenanceJobORM.created_at.asc())
                        .with_for_update(skip_locked=True)
                        .limit(1)
                    )
                    if row is None:
                        return None
                    if (
                        row.status == MaintenanceJobStatus.RUNNING.value
                        and row.attempt >= row.max_attempts
                    ):
                        row.status = MaintenanceJobStatus.DEAD_LETTER.value
                        row.finished_at = now
                        row.lease_owner = None
                        row.lease_expires_at = None
                        if not row.last_error:
                            row.last_error = (
                                "Worker lease expired after reaching max_attempts"
                            )
                        row.updated_at = now
                        continue

                    next_attempt = row.attempt + 1
                    row.status = MaintenanceJobStatus.RUNNING.value
                    row.attempt = next_attempt
                    row.lease_owner = lease_owner
                    row.lease_expires_at = now + timedelta(
                        seconds=self._config.lease_seconds
                    )
                    if row.started_at is None:
                        row.started_at = now
                    row.updated_at = now
                    snapshot = row_to_maintenance_snapshot(row)
                return ClaimedMaintenanceJob(
                    job=snapshot,
                    attempt=next_attempt,
                    lease_owner=lease_owner,
                )
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL maintenance job claim failed"
            ) from exc

    async def renew_lease(
        self,
        job_id: str,
        attempt: int,
        lease_owner: str,
    ) -> bool:
        """Extend the active worker lease in a short fenced transaction.

        Args:
            job_id: Claimed job identifier.
            attempt: Fenced execution attempt number.
            lease_owner: Worker identity holding the lease.

        Returns:
            True when the lease remained owned and was extended; False if fenced out.

        Raises:
            MaintenanceQueueUnavailableError: When PostgreSQL renewal fails.
        """
        now = datetime.now(UTC)
        new_expiry = now + timedelta(seconds=self._config.lease_seconds)
        try:
            async with (
                self._database.session_factory()() as session,
                session.begin(),
            ):
                renewed_id = await session.scalar(
                    update(MaintenanceJobORM)
                    .where(
                        MaintenanceJobORM.job_id == job_id,
                        MaintenanceJobORM.status == MaintenanceJobStatus.RUNNING.value,
                        MaintenanceJobORM.attempt == attempt,
                        MaintenanceJobORM.lease_owner == lease_owner,
                    )
                    .values(
                        lease_expires_at=new_expiry,
                        updated_at=now,
                    )
                    .returning(MaintenanceJobORM.job_id)
                )
                return renewed_id is not None
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL maintenance lease renewal failed"
            ) from exc

    async def complete_succeeded(
        self,
        job_id: str,
        attempt: int,
        result: EmbeddingReindexJobResult,
    ) -> bool:
        """Persist SUCCEEDED outcome fenced on (job_id, status='RUNNING', attempt).

        Args:
            job_id: Claimed job identifier.
            attempt: Fenced execution attempt number.
            result: Bounded embedding reindex batch result.

        Returns:
            True when the completion committed; False if fenced out by lease loss.

        Raises:
            MaintenanceQueueUnavailableError: When PostgreSQL update fails.
        """
        now = datetime.now(UTC)
        result_payload: JSONObject = {
            "scanned": result.scanned,
            "updated": result.updated,
            "skipped": result.skipped,
            "warnings": list(result.warnings),
        }
        try:
            async with (
                self._database.session_factory()() as session,
                session.begin(),
            ):
                completed_id = await session.scalar(
                    update(MaintenanceJobORM)
                    .where(
                        MaintenanceJobORM.job_id == job_id,
                        MaintenanceJobORM.status == MaintenanceJobStatus.RUNNING.value,
                        MaintenanceJobORM.attempt == attempt,
                    )
                    .values(
                        status=MaintenanceJobStatus.SUCCEEDED.value,
                        lease_owner=None,
                        lease_expires_at=None,
                        finished_at=now,
                        result_json=result_payload,
                        last_error=None,
                        updated_at=now,
                    )
                    .returning(MaintenanceJobORM.job_id)
                )
                return completed_id is not None
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL maintenance success completion failed"
            ) from exc

    async def complete_failed(
        self,
        job_id: str,
        attempt: int,
        error_summary: str,
    ) -> MaintenanceJobStatus | None:
        """Persist RETRYING or DEAD_LETTER fenced on (job_id, status='RUNNING', attempt).

        Args:
            job_id: Claimed job identifier.
            attempt: Fenced execution attempt number.
            error_summary: Bounded error summary from the failed attempt.

        Returns:
            New status (RETRYING or DEAD_LETTER), or None when fenced out.

        Raises:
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
                    .where(
                        MaintenanceJobORM.job_id == job_id,
                        MaintenanceJobORM.status == MaintenanceJobStatus.RUNNING.value,
                        MaintenanceJobORM.attempt == attempt,
                    )
                    .with_for_update()
                )
                if row is None:
                    return None
                row.lease_owner = None
                row.lease_expires_at = None
                row.last_error = error_summary
                row.updated_at = now
                if attempt < row.max_attempts:
                    row.status = MaintenanceJobStatus.RETRYING.value
                    row.available_at = now + timedelta(
                        seconds=self._config.retry_delay_seconds
                    )
                    return MaintenanceJobStatus.RETRYING
                row.status = MaintenanceJobStatus.DEAD_LETTER.value
                row.finished_at = now
                return MaintenanceJobStatus.DEAD_LETTER
        except (OSError, SQLAlchemyError) as exc:
            raise MaintenanceQueueUnavailableError(
                "PostgreSQL maintenance failure completion failed"
            ) from exc
