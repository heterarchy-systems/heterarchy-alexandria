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
from app.obsidian.application.service.notes.obsidian_batch_note_service import (
    ObsidianBatchNoteService,
)
from app.obsidian.domain.contracts.obsidian_batch_contracts import (
    BatchWriteOperation,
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
    BatchNoteWriteJobItem,
    BatchNoteWriteJobResult,
    EmbeddingReindexJobResult,
)
from app.operations.domain.event_enum.maintenance_job_enums import MaintenanceJobKind
from app.operations.infrastructure.maintenance_job_payload_store import (
    MaintenanceJobPayloadStore,
)
from app.operations.infrastructure.redis_maintenance_job_consumer import (
    RedisMaintenanceJobConsumer,
)
from app.operations.infrastructure.redis_maintenance_job_queue import (
    RedisMaintenanceJobSubmitter,
    create_maintenance_worker_client,
)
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
    try:
        submitter = RedisMaintenanceJobSubmitter(client, config)
        consumer = RedisMaintenanceJobConsumer(client, config, submitter)
        async with asyncio.TaskGroup() as task_group:
            for worker_index in range(config.worker_concurrency):
                task_group.create_task(
                    _supervise_consumer(
                        worker_index,
                        stop_event,
                        consumer,
                        database,
                        container,
                    ),
                    name=f"redis-maintenance-worker-{worker_index}",
                )
            try:
                yield
            finally:
                stop_event.set()
    finally:
        await client.aclose()


async def _supervise_consumer(
    worker_index: int,
    stop_event: asyncio.Event,
    consumer: RedisMaintenanceJobConsumer,
    database: Database,
    container: ApplicationContainer,
) -> None:
    """Restart a failed consumer without interrupting the HTTP service.

    Args:
        worker_index: Index used to identify the consumer.
        stop_event: Signal to stop accepting work.
        consumer: Redis delivery and status adapter.
        database: Shared database lifecycle owner.
        container: Backend providers for maintenance job execution.
    """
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


async def _consumer_loop(
    worker_index: int,
    stop_event: asyncio.Event,
    consumer: RedisMaintenanceJobConsumer,
    database: Database,
    container: ApplicationContainer,
) -> None:
    """Execute consumer loop.

    Args:
        worker_index: Worker index used by this operation.
        stop_event: Stop event used by this operation.
        consumer: Consumer used by this operation.
        database: Database used by this operation.
        container: Container used by this operation.
    """
    consumer_name = f"{socket.gethostname()}-{os.getpid()}-{worker_index}"
    while not stop_event.is_set():
        try:
            delivery = await _receive_until_stopped(consumer, consumer_name, stop_event)
        except MaintenanceQueueUnavailableError:
            logger.exception("maintenance queue receive failed")
            await _interruptible_sleep(stop_event, 2.0)
            continue
        if stop_event.is_set():
            return
        if delivery is None:
            continue
        try:
            await _process_delivery(delivery, consumer, database, container)
        except MaintenanceQueueUnavailableError:
            logger.exception("maintenance queue delivery transition failed")
            await _interruptible_sleep(stop_event, 2.0)


async def _receive_until_stopped(
    consumer: RedisMaintenanceJobConsumer,
    consumer_name: str,
    stop_event: asyncio.Event,
) -> MaintenanceJobDelivery | None:
    """Interrupt a blocking receive without cancelling admitted work.

    Args:
        consumer: Redis consumer waiting for a delivery.
        consumer_name: Identity used for Redis pending entries.
        stop_event: Backend shutdown signal.

    Returns:
        A delivery only while the worker is accepting new work.
    """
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


async def _process_delivery(
    delivery: MaintenanceJobDelivery,
    consumer: RedisMaintenanceJobConsumer,
    database: Database,
    container: ApplicationContainer,
) -> None:
    """Process delivery.

    Args:
        delivery: Delivery used by this operation.
        consumer: Consumer used by this operation.
        database: Database used by this operation.
        container: Container used by this operation.
    """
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
        result = await _execute_job(delivery, database, container)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        error_summary = _safe_error_summary(exc)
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
    if delivery.job.kind is MaintenanceJobKind.BATCH_NOTE_WRITE:
        try:
            await _delete_batch_payload(delivery.job.source_id, database)
        except asyncio.CancelledError:
            raise
        except Exception:
            # SUCCEEDED is already durable; retaining the payload is safer than
            # turning a cleanup failure into a second source-effect attempt.
            logger.exception(
                "maintenance batch payload cleanup deferred",
                extra={"job_id": delivery.job.job_id},
            )
    extra: dict[str, object] = {
        "job_id": delivery.job.job_id,
        "kind": delivery.job.kind.value,
        "attempt": attempt,
    }
    if isinstance(result, EmbeddingReindexJobResult):
        extra.update(
            scanned=result.scanned, updated=result.updated, skipped=result.skipped
        )
    else:
        extra.update(
            succeeded=result.succeeded,
            conflicted=result.conflicted,
            failed=result.failed,
        )
    logger.info("maintenance job succeeded", extra=extra)


async def _execute_job(
    delivery: MaintenanceJobDelivery,
    database: Database,
    container: ApplicationContainer,
) -> EmbeddingReindexJobResult | BatchNoteWriteJobResult:
    """Execute job.

    Args:
        delivery: Delivery used by this operation.
        database: Database used by this operation.
        container: Container used by this operation.

    Returns:
        Kind-specific bounded job result.
    """
    if delivery.job.kind is MaintenanceJobKind.BATCH_NOTE_WRITE:
        return await _execute_batch_note_write(delivery, database, container)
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


async def _execute_batch_note_write(
    delivery: MaintenanceJobDelivery,
    database: Database,
    container: ApplicationContainer,
) -> BatchNoteWriteJobResult:
    """Execute one staged batch note write job.

    Args:
        delivery: Delivery used by this operation.
        database: Database used by this operation.
        container: Container used by this operation.

    Returns:
        Bounded per-item CAS outcome of the staged batch.

    Raises:
        RuntimeError: When the staged payload is missing.
    """
    async with database.request_session() as session:
        payload = await MaintenanceJobPayloadStore(session).load(delivery.job.source_id)
    if payload is None:
        raise RuntimeError(
            f"maintenance job payload is missing: {delivery.job.source_id}"
        )
    raw_operations = payload["operations"]
    if not isinstance(raw_operations, list):
        raise RuntimeError("maintenance job payload operations are invalid")
    operations = [
        BatchWriteOperation.from_payload(operation) for operation in raw_operations
    ]
    async with database.request_session():
        batch_service: ObsidianBatchNoteService = await resolve_recovery_service(
            container.obsidian.batch_note_service
        )
        result = await batch_service.batch_write(operations)
    job_result = BatchNoteWriteJobResult(
        succeeded=result.succeeded,
        conflicted=result.conflicted,
        failed=result.failed,
        items=tuple(
            BatchNoteWriteJobItem(
                path=item.path,
                status=item.status,
                content_hash=item.content_hash,
                current_content_hash=item.current_content_hash,
            )
            for item in result.items
        ),
    )
    return job_result


async def _delete_batch_payload(payload_id: str, database: Database) -> None:
    """Delete a staged payload only after Redis SUCCEEDED is durable."""
    async with database.request_session() as session:
        await MaintenanceJobPayloadStore(session).delete(payload_id)


def _safe_error_summary(exc: Exception) -> str:
    """Execute safe error summary.

    Args:
        exc: Exception raised by the underlying operation.

    Returns:
        str result produced by safe error summary.
    """
    message = " ".join(str(exc).split())
    if message:
        return f"{type(exc).__name__}: {message}"[:1000]
    return type(exc).__name__


async def _interruptible_sleep(stop_event: asyncio.Event, seconds: float) -> None:
    """Execute interruptible sleep.

    Args:
        stop_event: Stop event used by this operation.
        seconds: Seconds used by this operation.
    """
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except TimeoutError:
        return
