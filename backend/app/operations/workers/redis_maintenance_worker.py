"""Bounded Redis Streams worker for CPU-heavy maintenance operations."""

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
    MaintenanceJobDelivery,
    MaintenanceJobNotAdmitted,
    MaintenanceQueueUnavailableError,
)
from app.operations.application.recovery.execution.recovery_run_contracts import (
    resolve_recovery_service,
)
from app.operations.domain.entities.maintenance_job import (
    EmbeddingReindexJobResult,
)
from app.operations.domain.event_enum.maintenance_job_enums import MaintenanceJobKind
from app.operations.infrastructure.redis_maintenance_job_consumer import (
    RedisMaintenanceJobConsumer,
)
from app.operations.infrastructure.redis_maintenance_job_queue import (
    RedisMaintenanceJobSubmitter,
    create_maintenance_worker_client,
)
from app.operations.workers.termination_signal import stop_on_termination_signal
from app.platform.config.redis_config import MaintenanceQueueConfig
from app.shared.infrastructure.database import Database

logger = logging.getLogger(__name__)


@asynccontextmanager
async def maintenance_worker_lifespan(
    config: MaintenanceQueueConfig,
    database: Database,
    container: ApplicationContainer,
) -> AsyncGenerator[None]:
    """Run maintenance consumers within the backend's lifetime.

    Args:
        config: Redis queue settings and worker limits.
        database: Backend-owned database with one session scope per job.
        container: Backend providers for maintenance operations.

    Yields:
        Control while the consumers are running or the queue is disabled.
    """
    if not config.queue_enabled or config.redis_url is None:
        yield
        return

    stop_event = asyncio.Event()
    client = create_maintenance_worker_client(config)

    async def supervise_consumer(worker_index: int) -> None:
        while not stop_event.is_set():
            try:
                await _consumer_loop(
                    worker_index, stop_event, consumer, database, container
                )
            except Exception:
                logger.exception(
                    "maintenance consumer failed", extra={"worker": worker_index}
                )
                await _interruptible_sleep(stop_event, 2.0)
            else:
                return

    try:
        submitter = RedisMaintenanceJobSubmitter(client, config)
        consumer = RedisMaintenanceJobConsumer(client, config, submitter)
        with stop_on_termination_signal(stop_event):
            async with asyncio.TaskGroup() as task_group:
                for worker_index in range(config.worker_concurrency):
                    task_group.create_task(
                        supervise_consumer(worker_index),
                        name=f"redis-maintenance-worker-{worker_index}",
                    )
                try:
                    yield
                finally:
                    stop_event.set()
    finally:
        await client.aclose()


async def _consumer_loop(
    worker_index: int,
    stop_event: asyncio.Event,
    consumer: RedisMaintenanceJobConsumer,
    database: Database,
    container: ApplicationContainer,
) -> None:
    consumer_name = f"{socket.gethostname()}-{os.getpid()}-{worker_index}"

    async def receive_until_stopped() -> MaintenanceJobDelivery | None:
        receive_task = asyncio.create_task(consumer.receive(consumer_name))
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            await asyncio.wait(
                (receive_task, stop_task), return_when=asyncio.FIRST_COMPLETED
            )
            if stop_event.is_set():
                return None
            return await receive_task
        finally:
            stop_task.cancel()
            receive_task.cancel()
            await asyncio.gather(stop_task, receive_task, return_exceptions=True)

    while not stop_event.is_set():
        try:
            delivery = await receive_until_stopped()
        except MaintenanceQueueUnavailableError:
            logger.exception("maintenance queue receive failed")
            await _interruptible_sleep(stop_event, 2.0)
            continue
        if stop_event.is_set():
            return
        if delivery is None:
            continue
        try:
            await _process_delivery(
                delivery, consumer, consumer_name, database, container
            )
        except MaintenanceQueueUnavailableError:
            logger.exception("maintenance queue delivery transition failed")
            await _interruptible_sleep(stop_event, 2.0)


async def _process_delivery(
    delivery: MaintenanceJobDelivery,
    consumer: RedisMaintenanceJobConsumer,
    consumer_name: str,
    database: Database,
    container: ApplicationContainer,
) -> None:
    """Process one claimed maintenance delivery under lease and attempt fences."""
    admission = await consumer.mark_running(delivery)
    if isinstance(admission, MaintenanceJobNotAdmitted):
        logger.warning(
            "maintenance job execution was not admitted",
            extra={
                "job_id": delivery.job.job_id,
                "stream_id": delivery.stream_id,
                "acknowledgement_repaired": admission.acknowledgement_repaired,
            },
        )
        return
    attempt = admission
    try:
        async with consumer.hold_lease(delivery, consumer_name):
            result = await _execute_job(delivery, database, container)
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
                "job_id": delivery.job.job_id,
                "kind": delivery.job.kind.value,
                "attempt": attempt,
                "error_summary": error_summary,
            },
        )
        terminal = await consumer.mark_failed(
            delivery,
            attempt,
            error_summary,
        )
        if terminal is None:
            logger.warning(
                "maintenance job failure outcome was fenced out",
                extra={
                    "job_id": delivery.job.job_id,
                    "stream_id": delivery.stream_id,
                    "attempt": attempt,
                },
            )
            return
        logger.warning(
            "maintenance job failure transition persisted",
            extra={
                "job_id": delivery.job.job_id,
                "kind": delivery.job.kind.value,
                "attempt": attempt,
                "terminal": terminal,
            },
        )
        return
    published = await consumer.mark_succeeded(delivery, attempt, result)
    if not published:
        logger.warning(
            "maintenance job success outcome was fenced out",
            extra={
                "job_id": delivery.job.job_id,
                "stream_id": delivery.stream_id,
                "attempt": attempt,
            },
        )
        return
    logger.info(
        "maintenance job succeeded",
        extra={
            "job_id": delivery.job.job_id,
            "kind": delivery.job.kind.value,
            "attempt": attempt,
            "scanned": result.scanned,
            "updated": result.updated,
            "skipped": result.skipped,
        },
    )


async def _execute_job(
    delivery: MaintenanceJobDelivery,
    database: Database,
    container: ApplicationContainer,
) -> EmbeddingReindexJobResult:
    """Execute one admitted embedding reindex maintenance job.

    Returns:
        Bounded embedding reindex job result.
    """
    if delivery.job.kind is not MaintenanceJobKind.EMBEDDING_REINDEX:
        raise RuntimeError(f"unsupported maintenance job kind: {delivery.job.kind}")
    async with database.request_session():
        service: ContextEmbeddingMaintenanceService = await resolve_recovery_service(
            container.maintenance_memory.context_maintenance_service
        )
        result = await service.reindex_embeddings(
            limit=delivery.job.limit,
            force=delivery.job.force,
        )
    return EmbeddingReindexJobResult(
        scanned=result.scanned,
        updated=result.updated,
        skipped=result.skipped,
        warnings=tuple(result.warnings),
    )


async def _interruptible_sleep(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except TimeoutError:
        return
