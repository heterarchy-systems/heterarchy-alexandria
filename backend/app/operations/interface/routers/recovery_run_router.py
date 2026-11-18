"""Routes for recovery run execution."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.container import ApplicationContainer
from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
    ContextEmbeddingMaintenanceService,
)
from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionRebuildService,
)
from app.operations.application.recovery.execution.recovery_run_contracts import (
    ObsidianRecoverySources,
    ObsidianRecoverySourcesFactory,
    RecoveryCallbacks,
)
from app.operations.application.recovery.execution.recovery_run_errors import (
    RecoveryInProgressError,
    RecoveryRunNotRetryableError,
    RecoveryRunObservationUnavailableError,
)
from app.operations.application.recovery.execution.recovery_run_service import (
    RecoveryRunService,
)
from app.operations.interface.schemas.operations.recovery_run_schema import (
    RecoveryRunRequestSchema,
    RecoveryRunResponse,
    RecoveryRunRetryRequestSchema,
)
from app.platform.middleware.database_session import (
    mark_database_transaction_independent,
)
from app.shared.infrastructure.database import Database

router = APIRouter(prefix="/operations/recovery", tags=["operations"])


@router.post(
    "/runs",
    response_model=RecoveryRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Start operational recovery",
    description="Run manual recovery when the dry-run plan allows execution.",
)
@inject
async def recovery_run(
    request: RecoveryRunRequestSchema,
    http_request: Request,
    database: Annotated[Database, Depends(Provide[ApplicationContainer.database])],
    context_service: Annotated[
        ContextEmbeddingMaintenanceService,
        Depends(Provide[ApplicationContainer.memory.context_maintenance_service]),
    ],
    obsidian_sources: Annotated[
        ObsidianRecoverySources,
        Depends(Provide[ApplicationContainer.obsidian.recovery_sources]),
    ],
    graph_projection_service: Annotated[
        ObsidianGraphProjectionRebuildService,
        Depends(
            Provide[ApplicationContainer.obsidian.graph_projection_rebuild_service]
        ),
    ],
    context_service_factory: Annotated[
        Callable[
            [],
            ContextEmbeddingMaintenanceService
            | Awaitable[ContextEmbeddingMaintenanceService],
        ],
        Depends(
            Provide[ApplicationContainer.memory.context_maintenance_service.provider]
        ),
    ],
    obsidian_sources_factory: Annotated[
        ObsidianRecoverySourcesFactory,
        Depends(Provide[ApplicationContainer.obsidian.recovery_sources.provider]),
    ],
    callbacks: Annotated[
        RecoveryCallbacks | None,
        Depends(Provide[ApplicationContainer.recovery_callbacks]),
    ] = None,
) -> RecoveryRunResponse:
    """Start or return an idempotent recovery run.

    Args:
        request: Recovery run request payload.
        database: Shared database coordinator.
        context_service: Context/RAG service.
        obsidian_sources: Fresh Obsidian recovery source capabilities.

        http_request: Http request used by this operation.
        context_service_factory: Factory that creates context service.
        obsidian_sources_factory: Factory that resolves fresh recovery source owners.
    Returns:
        Recovery run response.
    """
    mark_database_transaction_independent(http_request)
    service = RecoveryRunService(
        database=database,
        context_service=context_service,
        obsidian_sources=obsidian_sources,
        context_service_factory=context_service_factory,
        obsidian_sources_factory=obsidian_sources_factory,
        graph_projection_service=graph_projection_service,
        embedding_recovery_callback=None if callbacks is None else callbacks.embedding,
        graph_rebuild_callback=None if callbacks is None else callbacks.graph,
        link_diagnostics_callback=None if callbacks is None else callbacks.links,
        dlq_reconcile_callback=None if callbacks is None else callbacks.dlq,
        current_compact_reader_callback=None
        if callbacks is None
        else callbacks.current,
        embedding_batch_size=250
        if callbacks is None
        else callbacks.embedding_batch_size,
        embedding_max_batches=40
        if callbacks is None
        else callbacks.embedding_max_batches,
    )
    try:
        run = await service.start(request.to_contract())
    except RecoveryInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "RECOVERY_IN_PROGRESS",
                "active_recovery_run_id": exc.run_id,
                "idempotency_key": exc.idempotency_key,
            },
        ) from exc
    return RecoveryRunResponse.from_entity(run)


@router.post(
    "/runs/{run_id}/retry",
    response_model=RecoveryRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Retry operational recovery run",
    description="Start a new parent-linked retry for a persisted recovery run.",
)
@inject
async def retry_recovery_run(
    run_id: str,
    request: RecoveryRunRetryRequestSchema,
    http_request: Request,
    database: Annotated[Database, Depends(Provide[ApplicationContainer.database])],
    context_service: Annotated[
        ContextEmbeddingMaintenanceService,
        Depends(Provide[ApplicationContainer.memory.context_maintenance_service]),
    ],
    obsidian_sources: Annotated[
        ObsidianRecoverySources,
        Depends(Provide[ApplicationContainer.obsidian.recovery_sources]),
    ],
    graph_projection_service: Annotated[
        ObsidianGraphProjectionRebuildService,
        Depends(
            Provide[ApplicationContainer.obsidian.graph_projection_rebuild_service]
        ),
    ],
    context_service_factory: Annotated[
        Callable[
            [],
            ContextEmbeddingMaintenanceService
            | Awaitable[ContextEmbeddingMaintenanceService],
        ],
        Depends(
            Provide[ApplicationContainer.memory.context_maintenance_service.provider]
        ),
    ],
    obsidian_sources_factory: Annotated[
        ObsidianRecoverySourcesFactory,
        Depends(Provide[ApplicationContainer.obsidian.recovery_sources.provider]),
    ],
    callbacks: Annotated[
        RecoveryCallbacks | None,
        Depends(Provide[ApplicationContainer.recovery_callbacks]),
    ] = None,
) -> RecoveryRunResponse:
    """Retry a persisted recovery run.

    Args:
        run_id: Parent recovery run identifier.
        request: Retry recovery run request payload.
        database: Shared database coordinator.
        context_service: Context/RAG service.
        obsidian_sources: Fresh Obsidian recovery source capabilities.

        http_request: Http request used by this operation.
        context_service_factory: Factory that creates context service.
        obsidian_sources_factory: Factory that resolves fresh recovery source owners.
    Returns:
        Recovery run response.
    """
    mark_database_transaction_independent(http_request)
    service = RecoveryRunService(
        database=database,
        context_service=context_service,
        obsidian_sources=obsidian_sources,
        context_service_factory=context_service_factory,
        obsidian_sources_factory=obsidian_sources_factory,
        graph_projection_service=graph_projection_service,
        embedding_recovery_callback=None if callbacks is None else callbacks.embedding,
        graph_rebuild_callback=None if callbacks is None else callbacks.graph,
        link_diagnostics_callback=None if callbacks is None else callbacks.links,
        dlq_reconcile_callback=None if callbacks is None else callbacks.dlq,
        current_compact_reader_callback=None
        if callbacks is None
        else callbacks.current,
        embedding_batch_size=250
        if callbacks is None
        else callbacks.embedding_batch_size,
        embedding_max_batches=40
        if callbacks is None
        else callbacks.embedding_max_batches,
    )
    try:
        run = await service.retry(run_id, request.to_contract())
    except RecoveryInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "RECOVERY_IN_PROGRESS",
                "active_recovery_run_id": exc.run_id,
                "idempotency_key": exc.idempotency_key,
            },
        ) from exc
    except RecoveryRunObservationUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "RECOVERY_RUN_OBSERVATION_UNAVAILABLE",
                "run_id": exc.run_id,
            },
        ) from exc
    except RecoveryRunNotRetryableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "RECOVERY_RUN_NOT_RETRYABLE",
                "run_id": exc.run_id,
                "status": exc.status,
            },
        ) from exc
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "RECOVERY_RUN_NOT_FOUND",
                "run_id": run_id,
            },
        )
    return RecoveryRunResponse.from_entity(run)


@router.get(
    "/runs/{run_id}",
    response_model=RecoveryRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Get operational recovery run",
    description="Return the last persisted recovery manifest; RUNNING is not a liveness signal.",
)
@inject
async def get_recovery_run(
    run_id: str,
    database: Annotated[Database, Depends(Provide[ApplicationContainer.database])],
    context_service: Annotated[
        ContextEmbeddingMaintenanceService,
        Depends(Provide[ApplicationContainer.memory.context_maintenance_service]),
    ],
    obsidian_sources: Annotated[
        ObsidianRecoverySources,
        Depends(Provide[ApplicationContainer.obsidian.recovery_sources]),
    ],
    graph_projection_service: Annotated[
        ObsidianGraphProjectionRebuildService,
        Depends(
            Provide[ApplicationContainer.obsidian.graph_projection_rebuild_service]
        ),
    ],
) -> RecoveryRunResponse:
    """Return persisted recovery run by id.

    Args:
        run_id: Recovery run identifier.
        database: Shared database coordinator.
        context_service: Context/RAG service.
        obsidian_sources: Fresh Obsidian recovery source capabilities.

    Returns:
        Recovery run response.
    """
    service = RecoveryRunService(
        database=database,
        context_service=context_service,
        obsidian_sources=obsidian_sources,
        graph_projection_service=graph_projection_service,
    )
    try:
        run = await service.get(run_id)
    except RecoveryRunObservationUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "RECOVERY_RUN_OBSERVATION_UNAVAILABLE",
                "run_id": exc.run_id,
            },
        ) from exc
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "RECOVERY_RUN_NOT_FOUND",
                "run_id": run_id,
            },
        )
    return RecoveryRunResponse.from_entity(run)
