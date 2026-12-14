"""Operational service factories shared by the application container."""

from __future__ import annotations

from app.memory.application.integration.context_projection_integrity_service import (
    ContextProjectionIntegrityService,
)
from app.operations.application.readiness.operational_readiness_cache import (
    OperationalReadinessCache,
)
from app.operations.application.readiness.operational_readiness_service import (
    GraphProjectionReadinessPort,
    OperationalReadinessService,
)
from app.operations.infrastructure.postgres_maintenance_job_queue import (
    PostgresMaintenanceJobQueue,
)
from app.platform.composition.memory import ContextRetrievalRuntime
from app.platform.composition.obsidian import ObsidianRuntime
from app.platform.config.maintenance_config import MaintenanceQueueConfig
from app.shared.infrastructure.database import Database


def create_maintenance_job_submitter(
    database: Database,
    config: MaintenanceQueueConfig,
) -> PostgresMaintenanceJobQueue | None:
    """Create the shared PostgreSQL maintenance job queue authority.

    Args:
        database: Shared PostgreSQL database coordinator.
        config: Validated maintenance queue settings.

    Returns:
        PostgreSQL-backed job queue when enabled; otherwise None.
    """
    if not config.queue_enabled:
        return None
    return PostgresMaintenanceJobQueue(database=database, config=config)


def create_operational_readiness_service(
    database: Database,
    context_retrieval_runtime: ContextRetrievalRuntime,
    obsidian_runtime: ObsidianRuntime,
    readiness_cache: OperationalReadinessCache,
    projection_integrity_service: ContextProjectionIntegrityService,
    graph_projection_service: GraphProjectionReadinessPort,
) -> OperationalReadinessService:
    """Assemble one request-scoped operational readiness object graph.

    Args:
        database: Shared database lifecycle coordinator.
        context_retrieval_runtime: Request-scoped Context retrieval graph.
        obsidian_runtime: Request-scoped canonical source graph.
        readiness_cache: Bounded in-memory readiness TTL cache.
        projection_integrity_service: Persisted projection-integrity reader.
        graph_projection_service: Canonical PostgreSQL graph status reader.

    Returns:
        Request-scoped operational readiness service.
    """
    return OperationalReadinessService(
        database=database,
        context_service=context_retrieval_runtime.maintenance,
        obsidian_vault=obsidian_runtime.vault,
        readiness_cache=readiness_cache,
        projection_integrity_service=projection_integrity_service,
        graph_projection_service=graph_projection_service,
    )
