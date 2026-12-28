"""Bounded PostgreSQL worker for CPU-heavy background maintenance jobs."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial
from time import monotonic

from app.container import ApplicationContainer
from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
    ContextEmbeddingMaintenanceService,
)
from app.memory.infrastructure.providers.native_fastembed_embedding_provider import (
    NativeFastEmbedEmbeddingProvider,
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
from app.operations.infrastructure.postgres_maintenance_worker_store import (
    MaintenanceLeaseLostError,
    PostgresMaintenanceJobWorkerStore,
    fence_batch_commits,
)
from app.platform.composition.operations import (
    DisabledMaintenanceQueue,
    MaintenanceQueueState,
)
from app.platform.config.maintenance_config import MaintenanceQueueConfig
from app.platform.lifecycle.provider_resolution import resolve_provider
from app.shared.infrastructure.critical_task import run_critical_sync
from app.shared.infrastructure.database import Database

logger = logging.getLogger(__name__)

# Keep the separate indexing model warm across bursts without pinning it overnight.
_MODEL_IDLE_SECONDS = 300


@asynccontextmanager
async def maintenance_worker_lifespan(
    config: MaintenanceQueueConfig,
    database: Database,
    container: ApplicationContainer,
    queue_state: MaintenanceQueueState,
    stop_event: asyncio.Event,
) -> AsyncGenerator[None]:
    """Run PostgreSQL maintenance workers within the backend lifespan.

    Args:
        database: Backend-owned PostgreSQL coordinator.
        queue_state: Explicit enabled queue with shared wakeup event or disabled state.
        stop_event: Application-owned signal to stop workers.

    Yields:
        Control while workers are running or when the queue is disabled.
    """
    if isinstance(queue_state, DisabledMaintenanceQueue):
        yield
        return

    wakeup_event = queue_state.queue.wakeup_event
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
        worker_store: Short-transaction claim, lease, and completion store.
        database: Shared PostgreSQL coordinator for job execution scopes.
    """
    lease_owner = f"{socket.gethostname()}-{os.getpid()}-{worker_index}"
    last_job_end: float | None = None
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
            finally:
                last_job_end = monotonic()
            continue
        if stop_event.is_set():
            return
        if (
            last_job_end is not None
            and monotonic() - last_job_end >= _MODEL_IDLE_SECONDS
        ):
            provider = container.maintenance_memory.embedding_provider()
            if isinstance(provider, NativeFastEmbedEmbeddingProvider):
                await run_critical_sync(
                    partial(provider.release_idle_session, last_job_end)
                )
            last_job_end = None
        await _wait_for_wakeup_or_stop(
            stop_event=stop_event,
            wakeup_event=wakeup_event,
            timeout_seconds=config.poll_interval_seconds,
        )


async def _process_claimed_job(
    *,
    claimed: ClaimedMaintenanceJob,
    config: MaintenanceQueueConfig,
    worker_store: PostgresMaintenanceJobWorkerStore,
    database: Database,
    container: ApplicationContainer,
) -> None:
    """Own job execution until completion, lease loss, or worker cancellation.

    Args:
        worker_store: Short-transaction completion and lease store.
    """
    execution_task = asyncio.create_task(
        _execute_job(claimed, database, container),
        name=f"postgres-maint-exec-{claimed.job.job_id}",
    )
    interval = min(config.lease_seconds / 3.0, 30.0)
    loop = asyncio.get_running_loop()
    identity = {"job_id": claimed.job.job_id, "attempt": claimed.attempt}
    try:
        async with asyncio.timeout(config.lease_seconds) as lease:
            while not execution_task.done():
                await asyncio.wait({execution_task}, timeout=interval)
                if execution_task.done():
                    break
                next_deadline = loop.time() + config.lease_seconds
                try:
                    owned = await worker_store.renew_lease(
                        job_id=claimed.job.job_id,
                        attempt=claimed.attempt,
                        lease_owner=claimed.lease_owner,
                    )
                except MaintenanceQueueUnavailableError:
                    logger.warning(
                        "maintenance lease renewal unavailable", extra=identity
                    )
                    continue
                if not owned:
                    logger.warning("maintenance job lease lost", extra=identity)
                    return
                lease.reschedule(next_deadline)
    except TimeoutError:
        logger.warning("maintenance job lease timed out", extra=identity)
        return
    finally:
        if not execution_task.done():
            execution_task.cancel()
        await asyncio.gather(execution_task, return_exceptions=True)

    try:
        result = execution_task.result()
    except MaintenanceLeaseLostError:
        logger.warning("maintenance batch rolled back after lease loss", extra=identity)
        return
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
            lease_owner=claimed.lease_owner,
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
        lease_owner=claimed.lease_owner,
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
    """
    if claimed.job.kind is not MaintenanceJobKind.EMBEDDING_REINDEX:
        raise RuntimeError(f"unsupported maintenance job kind: {claimed.job.kind}")
    async with database.request_session() as session:
        fence_batch_commits(session, claimed)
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
    """Sleep up to seconds while waking early when stop_event is set."""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except TimeoutError:
        return
