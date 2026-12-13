"""Bounded PostgreSQL worker for CPU-heavy background maintenance jobs."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from app.container import ApplicationContainer
from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
    ContextEmbeddingMaintenanceService,
)
from app.operations.application.maintenance_job_queue import (
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    ClaimedMaintenanceJob,
    EmbeddingReindexJobResult,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.operations.infrastructure.postgres_maintenance_job_queue import (
    PostgresMaintenanceJobQueue,
)
from app.operations.infrastructure.postgres_maintenance_worker_store import (
    PostgresMaintenanceJobWorkerStore,
)
from app.operations.workers.termination_signal import stop_on_termination_signal
from app.platform.config.maintenance_config import MaintenanceQueueConfig
from app.platform.lifecycle.provider_resolution import resolve_provider
from app.shared.infrastructure.database import Database

logger = logging.getLogger(__name__)


@asynccontextmanager
async def maintenance_worker_lifespan(
    config: MaintenanceQueueConfig,
    database: Database,
    container: ApplicationContainer,
    queue: PostgresMaintenanceJobQueue | None = None,
) -> AsyncGenerator[None]:
    """Run PostgreSQL maintenance workers within the backend lifespan.

    Args:
        config: Maintenance queue settings and worker concurrency limits.
        database: Backend-owned PostgreSQL coordinator.
        container: Backend providers for bounded maintenance operations.
        queue: Optional queue authority sharing an in-process wakeup event.

    Yields:
        Control while workers are running or when the queue is disabled.
    """
    if not config.queue_enabled:
        yield
        return

    stop_event = asyncio.Event()
    wakeup_event = queue.wakeup_event if queue is not None else asyncio.Event()
    worker_store = PostgresMaintenanceJobWorkerStore(database=database, config=config)

    async def supervise_worker(worker_index: int) -> None:
        while not stop_event.is_set():
            try:
                await _worker_loop(
                    worker_index=worker_index,
                    stop_event=stop_event,
                    wakeup_event=wakeup_event,
                    config=config,
                    worker_store=worker_store,
                    database=database,
                    container=container,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "maintenance worker failed", extra={"worker": worker_index}
                )
                await _interruptible_sleep(
                    stop_event, min(config.poll_interval_seconds, 2.0)
                )
            else:
                return

    with stop_on_termination_signal(stop_event):
        async with asyncio.TaskGroup() as task_group:
            for worker_index in range(config.worker_concurrency):
                task_group.create_task(
                    supervise_worker(worker_index),
                    name=f"postgres-maintenance-worker-{worker_index}",
                )
            try:
                yield
            finally:
                stop_event.set()
                wakeup_event.set()


async def _worker_loop(
    *,
    worker_index: int,
    stop_event: asyncio.Event,
    wakeup_event: asyncio.Event,
    config: MaintenanceQueueConfig,
    worker_store: PostgresMaintenanceJobWorkerStore,
    database: Database,
    container: ApplicationContainer,
) -> None:
    """Poll and claim PostgreSQL maintenance jobs until stop_event is set.

    Args:
        worker_index: Numeric index of this worker task.
        stop_event: Graceful shutdown event.
        wakeup_event: In-process nudge event triggered on enqueue/retry.
        config: Validated maintenance queue configuration.
        worker_store: Short-transaction claim, lease, and completion store.
        database: Shared PostgreSQL coordinator for job execution scopes.
        container: Root DI container providing maintenance services.
    """
    lease_owner = f"{socket.gethostname()}-{os.getpid()}-{worker_index}"
    while not stop_event.is_set():
        wakeup_event.clear()
        try:
            claimed = await worker_store.claim_next(lease_owner)
        except MaintenanceQueueUnavailableError:
            logger.exception("maintenance queue claim failed")
            await _interruptible_sleep(
                stop_event, min(config.poll_interval_seconds, 2.0)
            )
            continue
        if stop_event.is_set():
            return
        if claimed is not None:
            try:
                await _process_claimed_job(
                    claimed=claimed,
                    config=config,
                    worker_store=worker_store,
                    database=database,
                    container=container,
                )
            except MaintenanceQueueUnavailableError:
                logger.exception("maintenance queue completion transition failed")
                await _interruptible_sleep(
                    stop_event, min(config.poll_interval_seconds, 2.0)
                )
            continue
        await _wait_for_wakeup_or_stop(
            stop_event=stop_event,
            wakeup_event=wakeup_event,
            timeout_seconds=config.poll_interval_seconds,
        )


@asynccontextmanager
async def _hold_lease(
    claimed: ClaimedMaintenanceJob,
    config: MaintenanceQueueConfig,
    worker_store: PostgresMaintenanceJobWorkerStore,
) -> AsyncGenerator[None]:
    """Renew a claimed job's lease via short independent sessions while executing.

    Args:
        claimed: Claimed job and attempt fencing metadata.
        config: Maintenance queue lease configuration.
        worker_store: PostgreSQL worker store owning fenced lease renewals.

    Yields:
        Control while periodic lease renewal is active.
    """
    renew_stop = asyncio.Event()
    interval = max(0.05, min(config.lease_seconds / 3.0, 30.0))

    async def renew_loop() -> None:
        while not renew_stop.is_set():
            await _interruptible_sleep(renew_stop, interval)
            if renew_stop.is_set():
                return
            try:
                still_owned = await worker_store.renew_lease(
                    job_id=claimed.job.job_id,
                    attempt=claimed.attempt,
                    lease_owner=claimed.lease_owner,
                )
                if not still_owned:
                    logger.warning(
                        "maintenance job lease was lost during execution",
                        extra={
                            "job_id": claimed.job.job_id,
                            "attempt": claimed.attempt,
                        },
                    )
                    return
            except MaintenanceQueueUnavailableError:
                logger.warning(
                    "maintenance job lease renewal encountered transient DB error",
                    extra={"job_id": claimed.job.job_id, "attempt": claimed.attempt},
                )

    renew_task = asyncio.create_task(
        renew_loop(),
        name=f"postgres-maint-lease-{claimed.job.job_id}",
    )
    try:
        yield
    finally:
        renew_stop.set()
        renew_task.cancel()
        await asyncio.gather(renew_task, return_exceptions=True)


async def _process_claimed_job(
    *,
    claimed: ClaimedMaintenanceJob,
    config: MaintenanceQueueConfig,
    worker_store: PostgresMaintenanceJobWorkerStore,
    database: Database,
    container: ApplicationContainer,
) -> None:
    """Execute one claimed job with periodic lease renewal and fenced completion.

    Args:
        claimed: Claimed maintenance job snapshot and fencing attempt.
        config: Maintenance queue settings.
        worker_store: Short-transaction completion and lease store.
        database: PostgreSQL database coordinator.
        container: Application dependency container.
    """
    try:
        async with _hold_lease(claimed, config, worker_store):
            result = await _execute_job(claimed, database, container)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        message = " ".join(str(exc).split())
        error_summary = (
            f"{type(exc).__name__}: {message}"[:1000] if message else type(exc).__name__
        )
        logger.error(
            "maintenance job execution failed",
            exc_info=(type(exc), exc, exc.__traceback__),
            extra={
                "job_id": claimed.job.job_id,
                "kind": claimed.job.kind.value,
                "attempt": claimed.attempt,
                "error_summary": error_summary,
            },
        )
        next_status = await worker_store.complete_failed(
            job_id=claimed.job.job_id,
            attempt=claimed.attempt,
            error_summary=error_summary,
        )
        if next_status is None:
            logger.warning(
                "maintenance job failure outcome was fenced out",
                extra={"job_id": claimed.job.job_id, "attempt": claimed.attempt},
            )
            return
        logger.warning(
            "maintenance job failure transition persisted",
            extra={
                "job_id": claimed.job.job_id,
                "kind": claimed.job.kind.value,
                "attempt": claimed.attempt,
                "terminal": next_status is MaintenanceJobStatus.DEAD_LETTER,
            },
        )
        return

    published = await worker_store.complete_succeeded(
        job_id=claimed.job.job_id,
        attempt=claimed.attempt,
        result=result,
    )
    if not published:
        logger.warning(
            "maintenance job success outcome was fenced out",
            extra={"job_id": claimed.job.job_id, "attempt": claimed.attempt},
        )
        return
    logger.info(
        "maintenance job succeeded",
        extra={
            "job_id": claimed.job.job_id,
            "kind": claimed.job.kind.value,
            "attempt": claimed.attempt,
            "scanned": result.scanned,
            "updated": result.updated,
            "skipped": result.skipped,
        },
    )


async def _execute_job(
    claimed: ClaimedMaintenanceJob,
    database: Database,
    container: ApplicationContainer,
) -> EmbeddingReindexJobResult:
    """Execute one admitted embedding reindex maintenance job.

    Args:
        claimed: Claimed maintenance job after the claim session has closed.
        database: Shared PostgreSQL database coordinator.
        container: Root application container.

    Returns:
        Bounded embedding reindex job result.
    """
    if claimed.job.kind is not MaintenanceJobKind.EMBEDDING_REINDEX:
        raise RuntimeError(f"unsupported maintenance job kind: {claimed.job.kind}")
    async with database.request_session():
        service: ContextEmbeddingMaintenanceService = await resolve_provider(
            container.maintenance_memory.context_maintenance_service
        )
        result = await service.reindex_embeddings(
            limit=claimed.job.limit,
            force=claimed.job.force,
        )
    return EmbeddingReindexJobResult(
        scanned=result.scanned,
        updated=result.updated,
        skipped=result.skipped,
        warnings=tuple(result.warnings),
    )


async def _wait_for_wakeup_or_stop(
    *,
    stop_event: asyncio.Event,
    wakeup_event: asyncio.Event,
    timeout_seconds: float,
) -> None:
    """Wait until nudged by enqueue/retry, stopped, or poll timeout expires.

    Args:
        stop_event: Graceful worker shutdown signal.
        wakeup_event: Queue nudge signal triggered after commit.
        timeout_seconds: Maximum idle poll wait duration in seconds.
    """
    stop_task = asyncio.create_task(stop_event.wait())
    wake_task = asyncio.create_task(wakeup_event.wait())
    try:
        await asyncio.wait(
            (stop_task, wake_task),
            timeout=timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        stop_task.cancel()
        wake_task.cancel()
        await asyncio.gather(stop_task, wake_task, return_exceptions=True)


async def _interruptible_sleep(stop_event: asyncio.Event, seconds: float) -> None:
    """Sleep up to seconds while waking early when stop_event is set.

    Args:
        stop_event: Shutdown event to monitor.
        seconds: Sleep duration in seconds.
    """
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except TimeoutError:
        return
