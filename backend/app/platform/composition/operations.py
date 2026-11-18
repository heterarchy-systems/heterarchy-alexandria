"""Operational service factories shared by the application container."""

from __future__ import annotations

from redis.asyncio import Redis

from app.memory.application.integration.context_projection_integrity_service import (
    ContextProjectionIntegrityService,
)
from app.memory.application.reconciliation.runtime.memory_reconciliation_readiness_service import (
    MemoryReconciliationReadinessService,
)
from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterReader,
    MaintenanceDeadLetterWriter,
    MaintenanceJobSubmitter,
)
from app.operations.application.readiness.operational_readiness_cache import (
    OperationalReadinessCache,
)
from app.operations.application.readiness.operational_readiness_service import (
    GraphProjectionReadinessPort,
    OperationalReadinessService,
)
from app.operations.application.readiness.operational_retrieval_canary_service import (
    OperationalRetrievalCanaryService,
)
from app.operations.application.readiness.operational_runtime_provenance_service import (
    OperationalRuntimeProvenanceService,
)
from app.operations.infrastructure.maintenance_queue.mutations import (
    RedisDeadLetterWriter,
)
from app.operations.infrastructure.maintenance_queue.sources import (
    RedisDeadLetterReader,
)
from app.operations.infrastructure.redis_maintenance_job_queue import (
    RedisMaintenanceJobSubmitter,
)
from app.platform.composition.memory import ContextRetrievalRuntime
from app.platform.composition.obsidian import ObsidianRuntime
from app.platform.config.app_config import AppConfig
from app.platform.config.redis_config import MaintenanceQueueConfig
from app.shared.infrastructure.database import Database


def create_maintenance_job_submitter(
    client: Redis | None,
    config: MaintenanceQueueConfig,
) -> MaintenanceJobSubmitter | None:
    """Create the shared API-facing maintenance queue adapter.

    Args:
        client: Shared process-wide Redis client, or None when Redis is disabled.
        config: Validated Redis Streams maintenance queue settings.

    Returns:
        Redis-backed job submitter when the queue is enabled; otherwise None.
    """
    if not config.queue_enabled or client is None or config.redis_url is None:
        return None
    return RedisMaintenanceJobSubmitter(client=client, config=config)


def create_maintenance_dead_letter_reader(
    client: Redis | None,
    config: MaintenanceQueueConfig,
    submitter: MaintenanceJobSubmitter | None,
) -> MaintenanceDeadLetterReader | None:
    """Create the shared DLQ reader when its Redis/job dependencies are enabled.

    Args:
        client: Existing process-wide Redis client, or None when disabled.
        config: Validated Redis Streams maintenance queue settings.
        submitter: Existing job submitter used to read referenced job snapshots.

    Returns:
        Redis-backed DLQ reader when all required dependencies are available.
    """
    if (
        not config.queue_enabled
        or client is None
        or config.redis_url is None
        or submitter is None
    ):
        return None
    return RedisDeadLetterReader(
        client=client,
        config=config,
        submitter=submitter,
    )


def create_maintenance_dead_letter_writer(
    client: Redis | None,
    config: MaintenanceQueueConfig,
    submitter: MaintenanceJobSubmitter | None,
    reader: MaintenanceDeadLetterReader | None,
) -> MaintenanceDeadLetterWriter | None:
    """Create the shared DLQ writer after its read and job capabilities exist.

    Args:
        client: Existing process-wide Redis client, or None when disabled.
        config: Validated Redis Streams maintenance queue settings.
        submitter: Existing job submitter used by DLQ lifecycle operations.
        reader: Existing DLQ reader used by the writer's read-back operations.

    Returns:
        Redis-backed DLQ writer when all required dependencies are available.
    """
    if (
        not config.queue_enabled
        or client is None
        or config.redis_url is None
        or submitter is None
        or reader is None
    ):
        return None
    return RedisDeadLetterWriter(
        client=client,
        config=config,
        submitter=submitter,
        reader=reader,
    )


def create_operational_readiness_service(
    config: AppConfig,
    database: Database,
    context_retrieval_runtime: ContextRetrievalRuntime,
    obsidian_runtime: ObsidianRuntime,
    reconciliation_service: MemoryReconciliationReadinessService | None,
    readiness_cache: OperationalReadinessCache,
    projection_integrity_service: ContextProjectionIntegrityService,
    runtime_provenance_service: OperationalRuntimeProvenanceService,
    graph_projection_service: GraphProjectionReadinessPort,
) -> OperationalReadinessService:
    """Assemble one request-scoped operational readiness object graph.

    Args:
        config: Validated application configuration.
        database: Shared database lifecycle coordinator.
        context_retrieval_runtime: Request-scoped Context retrieval graph.
        obsidian_runtime: Request-scoped canonical source graph.
        reconciliation_service: Optional memory reconciliation diagnostics service.
        readiness_cache: Bounded fail-open readiness cache.
        projection_integrity_service: Persisted projection-integrity reader.
        runtime_provenance_service: Application-scoped immutable provenance probe.
        graph_projection_service: Canonical PostgreSQL graph status reader.

    Returns:
        Request-scoped readiness service using one Context runtime for health and canary.
    """
    retrieval_canary_service = OperationalRetrievalCanaryService(
        context_service=context_retrieval_runtime.search,
        query=config.readiness_canary_query,
        limit=config.readiness_canary_limit,
    )
    return OperationalReadinessService(
        database=database,
        context_service=context_retrieval_runtime.maintenance,
        obsidian_vault=obsidian_runtime.vault,
        obsidian_data_integrity=obsidian_runtime.inventory,
        reconciliation_service=reconciliation_service,
        readiness_cache=readiness_cache,
        runtime_provenance_service=runtime_provenance_service,
        retrieval_canary_service=retrieval_canary_service,
        projection_integrity_service=projection_integrity_service,
        graph_projection_service=graph_projection_service,
    )
