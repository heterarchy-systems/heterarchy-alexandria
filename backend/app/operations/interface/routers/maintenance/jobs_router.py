"""PostgreSQL maintenance job submission, status, and dead-letter routes."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.container import ApplicationContainer
from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterNotFoundError,
    MaintenanceJobSubmitter,
    MaintenanceSubmissionRateLimitError,
)
from app.operations.domain.entities.maintenance_job import MaintenanceJobRequest
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.operations.interface.routers.maintenance.dependencies import (
    _required_submitter,
)
from app.operations.interface.routers.maintenance.route_exceptions import (
    MAINTENANCE_DEAD_LETTER_ROUTE_EXCEPTION_MAPPING,
    MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING,
)
from app.operations.interface.schemas.operations.maintenance.job_schema import (
    EmbeddingReindexJobRequest,
    MaintenanceDeadLetterListResponse,
    MaintenanceDeadLetterRetryRequest,
    MaintenanceDeadLetterRetryResponse,
    MaintenanceJobResponse,
    MaintenanceJobsRequest,
    MaintenanceJobsResponse,
    MaintenanceQueueStatusResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.type_validation.strict_json_body import model_validate_json_body

router = APIRouter(prefix="/operations/maintenance", tags=["operations"])


@router.post("/jobs/batch-status", response_model=MaintenanceJobsResponse)
@router_exception_status(MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING)
@inject
async def get_maintenance_jobs(
    request: Annotated[
        MaintenanceJobsRequest,
        Depends(model_validate_json_body(MaintenanceJobsRequest)),
    ],
    submitter: Annotated[
        MaintenanceJobSubmitter | None,
        Depends(Provide[ApplicationContainer.maintenance_job_submitter]),
    ],
) -> MaintenanceJobsResponse:
    """Read bounded batch progress through the PostgreSQL queue authority.

    Args:
        request: Existing job identifiers to inspect.
        submitter: Injected maintenance status reader.

    Returns:
        Known snapshots and explicit absent identities.
    """
    queue = _required_submitter(submitter)
    snapshots = await queue.get_many(tuple(request.job_ids))
    return MaintenanceJobsResponse(
        jobs=[
            MaintenanceJobResponse.from_entity(item)
            for item in snapshots
            if item is not None
        ],
        missing_job_ids=[
            job_id
            for job_id, item in zip(request.job_ids, snapshots, strict=True)
            if item is None
        ],
    )


@router.post(
    "/embedding-reindex/jobs",
    response_model=MaintenanceJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue an embedding reindex job",
    description=(
        "Submit a deduplicated PostgreSQL maintenance job. The backend runs "
        "bounded embedding work in the background under short-lived leases."
    ),
)
@router_exception_status(MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING)
@inject
async def enqueue_embedding_reindex_job(
    request: Annotated[
        EmbeddingReindexJobRequest,
        Depends(model_validate_json_body(EmbeddingReindexJobRequest)),
    ],
    response: Response,
    submitter: Annotated[
        MaintenanceJobSubmitter | None,
        Depends(Provide[ApplicationContainer.maintenance_job_submitter]),
    ],
) -> MaintenanceJobResponse:
    """Queue one bounded embedding reindex operation.

    Args:
        request: Validated HTTP maintenance job request.
        response: FastAPI response used to publish deduplication headers.
        submitter: Injected maintenance queue submission port.

    Returns:
        Operator-visible queued or deduplicated maintenance job response.
    """
    queue = _required_submitter(submitter)
    try:
        snapshot = await queue.enqueue(
            MaintenanceJobRequest(
                kind=MaintenanceJobKind.EMBEDDING_REINDEX,
                requested_by=request.requested_by,
                source_id=request.source_id,
                limit=request.limit,
                force=request.force,
            )
        )
    except MaintenanceSubmissionRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Maintenance submission rate limit exceeded",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    if snapshot.deduplicated:
        response.headers["X-Alexandria-Deduplicated"] = "true"
    return MaintenanceJobResponse.from_entity(snapshot)


@router.get(
    "/jobs/{job_id}",
    response_model=MaintenanceJobResponse,
    status_code=status.HTTP_200_OK,
    summary="Get a maintenance job",
)
@router_exception_status(MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING)
@inject
async def get_maintenance_job(
    job_id: str,
    submitter: Annotated[
        MaintenanceJobSubmitter | None,
        Depends(Provide[ApplicationContainer.maintenance_job_submitter]),
    ],
) -> MaintenanceJobResponse:
    """Return one maintenance job snapshot.

    Args:
        job_id: Maintenance job identifier from queue submission.
        submitter: Injected maintenance queue query port.

    Returns:
        Operator-visible maintenance job lifecycle response.
    """
    queue = _required_submitter(submitter)
    snapshot = await queue.get(job_id)
    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Maintenance job was not found",
        )
    return MaintenanceJobResponse.from_entity(snapshot)


@router.get(
    "/queue/status",
    response_model=MaintenanceQueueStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Get maintenance queue status",
)
@router_exception_status(MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING)
@inject
async def get_maintenance_queue_status(
    submitter: Annotated[
        MaintenanceJobSubmitter | None,
        Depends(Provide[ApplicationContainer.maintenance_job_submitter]),
    ],
) -> MaintenanceQueueStatusResponse:
    """Return aggregate PostgreSQL maintenance queue status counts.

    Args:
        submitter: Injected maintenance queue query port.

    Returns:
        Operator-visible aggregate queue status response.
    """
    queue = _required_submitter(submitter)
    snapshot = await queue.queue_status()
    return MaintenanceQueueStatusResponse.from_entity(snapshot)


@router.get(
    "/dead-letters",
    response_model=MaintenanceDeadLetterListResponse,
    status_code=status.HTTP_200_OK,
    summary="List dead-letter maintenance jobs",
)
@router_exception_status(MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING)
@inject
async def list_maintenance_dead_letters(
    submitter: Annotated[
        MaintenanceJobSubmitter | None,
        Depends(Provide[ApplicationContainer.maintenance_job_submitter]),
    ],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> MaintenanceDeadLetterListResponse:
    """List newest DEAD_LETTER rows from PostgreSQL maintenance_jobs.

    Args:
        submitter: Injected maintenance queue query port.
        limit: Maximum number of dead-letter entries to return.

    Returns:
        Bounded dead-letter listing response.
    """
    queue = _required_submitter(submitter)
    entries = await queue.list_dead_letters(limit)
    return MaintenanceDeadLetterListResponse(
        entries=tuple(MaintenanceJobResponse.from_entity(entry) for entry in entries)
    )


@router.get(
    "/dead-letters/{job_id}",
    response_model=MaintenanceJobResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect one dead-letter maintenance job",
)
@router_exception_status(MAINTENANCE_DEAD_LETTER_ROUTE_EXCEPTION_MAPPING)
@inject
async def get_maintenance_dead_letter(
    job_id: str,
    submitter: Annotated[
        MaintenanceJobSubmitter | None,
        Depends(Provide[ApplicationContainer.maintenance_job_submitter]),
    ],
) -> MaintenanceJobResponse:
    """Return one DEAD_LETTER maintenance job snapshot by job_id.

    Args:
        job_id: Dead-letter maintenance job identifier.
        submitter: Injected maintenance queue query port.

    Returns:
        Dead-letter maintenance job snapshot.
    """
    queue = _required_submitter(submitter)
    snapshot = await queue.get(job_id)
    if snapshot is None or snapshot.status is not MaintenanceJobStatus.DEAD_LETTER:
        raise MaintenanceDeadLetterNotFoundError(
            f"Dead-letter job {job_id!r} was not found"
        )
    return MaintenanceJobResponse.from_entity(snapshot)


@router.post(
    "/dead-letters/{job_id}/retry",
    response_model=MaintenanceDeadLetterRetryResponse,
    status_code=status.HTTP_200_OK,
    summary="Retry one dead-letter maintenance job",
)
@router_exception_status(MAINTENANCE_DEAD_LETTER_ROUTE_EXCEPTION_MAPPING)
@inject
async def retry_maintenance_dead_letter(
    job_id: str,
    request: Annotated[
        MaintenanceDeadLetterRetryRequest,
        Depends(model_validate_json_body(MaintenanceDeadLetterRetryRequest)),
    ],
    submitter: Annotated[
        MaintenanceJobSubmitter | None,
        Depends(Provide[ApplicationContainer.maintenance_job_submitter]),
    ],
) -> MaintenanceDeadLetterRetryResponse:
    """Preview or reset a DEAD_LETTER job back to QUEUED with attempt=0.

    Args:
        job_id: Target dead-letter maintenance job identifier.
        request: Validated dry-run flag and operator retry reason.
        submitter: Injected maintenance queue mutation port.

    Returns:
        Bounded same-ID retry preview or requeue result.
    """
    queue = _required_submitter(submitter)
    result = await queue.retry_dead_letter(
        job_id,
        dry_run=request.dry_run,
        reason=request.reason,
    )
    return MaintenanceDeadLetterRetryResponse.from_entity(result)
