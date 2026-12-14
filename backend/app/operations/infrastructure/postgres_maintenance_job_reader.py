"""PostgreSQL read-side query store for durable maintenance job snapshots."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.operations.application.maintenance_job_queue import (
    MaintenanceJobReader,
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    EmbeddingReindexJobResult,
    MaintenanceJobSnapshot,
    MaintenanceQueueSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.operations.infrastructure.maintenance_models import MaintenanceJobORM
from app.shared.infrastructure.database import Database
from app.shared.types.extra_types import JSONObject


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


class PostgresMaintenanceJobReader(MaintenanceJobReader):
    """Read-only PostgreSQL query implementation for maintenance job state."""

    def __init__(self, database: Database) -> None:
        """Bind the PostgreSQL database coordinator.

        Args:
            database: Shared PostgreSQL database coordinator.
        """
        self._database = database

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
