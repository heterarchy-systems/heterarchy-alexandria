"""Operational service factories shared by the application container."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from app.operations.application.maintenance_job_queue import (
    MaintenanceQueueUnavailableError,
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

logger = logging.getLogger(__name__)

type ChunkMutationHook = Callable[[], Awaitable[None]]


async def noop_chunk_mutation_hook() -> None:
    """Explicit no-op hook used when background embedding queuing is disabled."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EnabledMaintenanceQueue:
    """Active PostgreSQL maintenance queue."""

    queue: PostgresMaintenanceJobQueue


@dataclass(frozen=True, slots=True, kw_only=True)
class DisabledMaintenanceQueue:
    """Explicit disabled state when background maintenance queuing is turned off."""


type MaintenanceQueueState = EnabledMaintenanceQueue | DisabledMaintenanceQueue


def create_maintenance_job_submitter(
    database: Database,
    config: MaintenanceQueueConfig,
) -> MaintenanceQueueState:
    """Create the explicit maintenance queue state authority.

    Args:
        database: Shared PostgreSQL database coordinator.

    Returns:
        EnabledMaintenanceQueue with shared wakeup event, or DisabledMaintenanceQueue.
    """
    if not config.queue_enabled:
        return DisabledMaintenanceQueue()
    return EnabledMaintenanceQueue(
        queue=PostgresMaintenanceJobQueue(database=database, config=config)
    )


def create_auto_embedding_mutation_hook(
    queue_state: MaintenanceQueueState,
) -> ChunkMutationHook:
    """Build a best-effort callback that enqueues background embedding work.

    Returns:
        Required async hook (explicit no-op when background queuing is disabled).
    """
    if isinstance(queue_state, DisabledMaintenanceQueue):
        return noop_chunk_mutation_hook
    submitter = queue_state.queue

    async def _on_chunks_mutated() -> None:
        """Schedule one coalesced background embedding reindex without failing writes."""
        try:
            await submitter.enqueue_auto_embedding_reindex()
        except MaintenanceQueueUnavailableError, OSError, SQLAlchemyError:
            logger.warning(
                "auto embedding reindex enqueue failed after note mutation",
                exc_info=True,
            )

    return _on_chunks_mutated


def create_operational_readiness_service(
    database: Database,
    context_retrieval_runtime: ContextRetrievalRuntime,
    obsidian_runtime: ObsidianRuntime,
    readiness_cache: OperationalReadinessCache,
    graph_projection_service: GraphProjectionReadinessPort,
) -> OperationalReadinessService:
    """Assemble one request-scoped operational readiness object graph.

    Args:
        database: Shared database lifecycle coordinator.
    """
    return OperationalReadinessService(
        database=database,
        context_service=context_retrieval_runtime.maintenance,
        obsidian_vault=obsidian_runtime.vault,
        readiness_cache=readiness_cache,
        graph_projection_service=graph_projection_service,
    )
