"""Redis Streams maintenance job submission and status routes."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, status

from app.container import ApplicationContainer
from app.operations.application.maintenance_dlq_service import (
    MaintenanceDeadLetterLifecycleService,
)
from app.operations.interface.routers.maintenance.dependencies import (
    _required_dlq_service,
)
from app.operations.interface.routers.maintenance.route_exceptions import (
    MAINTENANCE_DEAD_LETTER_RETIRE_ROUTE_EXCEPTION_MAPPING,
    MAINTENANCE_DEAD_LETTER_RETRY_ROUTE_EXCEPTION_MAPPING,
    MAINTENANCE_DEAD_LETTER_ROUTE_EXCEPTION_MAPPING,
)
from app.operations.interface.schemas.operations.maintenance.dead_letter_inspection_schema import (
    MaintenanceDeadLetterInspectionResponse,
)
from app.operations.interface.schemas.operations.maintenance.dead_letter_lifecycle_schema import (
    MaintenanceDeadLetterReconcileResponse,
    MaintenanceDeadLetterRetireRequest,
    MaintenanceDeadLetterRetireResponse,
    MaintenanceDeadLetterRetryRequest,
    MaintenanceDeadLetterRetryResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.type_validation.strict_json_body import model_validate_json_body

router = APIRouter(prefix="/operations/maintenance", tags=["operations"])


@router.get(
    "/dead-letters/{entry_id}",
    response_model=MaintenanceDeadLetterInspectionResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect one maintenance dead-letter entry",
)
@router.get(
    "/dead-letters/{entry_id}/inspect",
    response_model=MaintenanceDeadLetterInspectionResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
)
@router_exception_status(MAINTENANCE_DEAD_LETTER_ROUTE_EXCEPTION_MAPPING)
@inject
async def inspect_maintenance_dead_letter(
    entry_id: str,
    service: Annotated[
        MaintenanceDeadLetterLifecycleService | None,
        Depends(Provide[ApplicationContainer.maintenance_dlq_service]),
    ],
) -> MaintenanceDeadLetterInspectionResponse:
    """Inspect exact live or archived dead-letter evidence.

    Args:
        entry_id: Dead-letter stream entry identifier.
        service: Injected DLQ lifecycle application service.

    Returns:
        Operator-visible dead-letter inspection response.
    """
    lifecycle = _required_dlq_service(service)
    result = await lifecycle.inspect(entry_id)
    return MaintenanceDeadLetterInspectionResponse.from_entity(result)


@router.post(
    "/dead-letters/{entry_id}/retry",
    response_model=MaintenanceDeadLetterRetryResponse,
    status_code=status.HTTP_200_OK,
    summary="Retry one maintenance dead-letter entry",
)
@router_exception_status(MAINTENANCE_DEAD_LETTER_RETRY_ROUTE_EXCEPTION_MAPPING)
@inject
async def retry_maintenance_dead_letter(
    entry_id: str,
    request: Annotated[
        MaintenanceDeadLetterRetryRequest,
        Depends(model_validate_json_body(MaintenanceDeadLetterRetryRequest)),
    ],
    service: Annotated[
        MaintenanceDeadLetterLifecycleService | None,
        Depends(Provide[ApplicationContainer.maintenance_dlq_service]),
    ],
) -> MaintenanceDeadLetterRetryResponse:
    """Preview or same-ID retry one evidence-approved terminal job.

    Args:
        entry_id: Dead-letter stream entry identifier.
        request: Validated retry preview/apply request.
        service: Injected DLQ lifecycle application service.

    Returns:
        Bounded same-ID retry response.
    """
    lifecycle = _required_dlq_service(service)
    result = await lifecycle.retry(
        entry_id,
        dry_run=request.dry_run,
        reason=request.reason,
    )
    return MaintenanceDeadLetterRetryResponse.from_entity(result)


@router.post(
    "/dead-letters/{entry_id}/reconcile",
    response_model=MaintenanceDeadLetterReconcileResponse,
    status_code=status.HTTP_200_OK,
    summary="Reconcile one maintenance dead-letter entry",
)
@router_exception_status(MAINTENANCE_DEAD_LETTER_ROUTE_EXCEPTION_MAPPING)
@inject
async def reconcile_maintenance_dead_letter(
    entry_id: str,
    service: Annotated[
        MaintenanceDeadLetterLifecycleService | None,
        Depends(Provide[ApplicationContainer.maintenance_dlq_service]),
    ],
) -> MaintenanceDeadLetterReconcileResponse:
    """Reconcile retained dead-letter evidence without mutating the queue.

    Args:
        entry_id: Dead-letter stream entry identifier.
        service: Injected DLQ lifecycle application service.

    Returns:
        Operator-visible dead-letter reconciliation response.
    """
    lifecycle = _required_dlq_service(service)
    result = await lifecycle.reconcile(entry_id)
    return MaintenanceDeadLetterReconcileResponse.from_entity(result)


@router.post(
    "/dead-letters/{entry_id}/retire",
    response_model=MaintenanceDeadLetterRetireResponse,
    status_code=status.HTTP_200_OK,
    summary="Retire one maintenance dead-letter entry",
)
@router_exception_status(MAINTENANCE_DEAD_LETTER_RETIRE_ROUTE_EXCEPTION_MAPPING)
@inject
async def retire_maintenance_dead_letter(
    entry_id: str,
    request: Annotated[
        MaintenanceDeadLetterRetireRequest,
        Depends(model_validate_json_body(MaintenanceDeadLetterRetireRequest)),
    ],
    service: Annotated[
        MaintenanceDeadLetterLifecycleService | None,
        Depends(Provide[ApplicationContainer.maintenance_dlq_service]),
    ],
) -> MaintenanceDeadLetterRetireResponse:
    """Archive provenance before exact Redis cleanup of one entry.

    Args:
        entry_id: Dead-letter stream entry identifier.
        request: Validated retirement classification and operator metadata.
        service: Injected DLQ lifecycle application service.

    Returns:
        Durable retirement provenance and cleanup state.
    """
    lifecycle = _required_dlq_service(service)
    result = await lifecycle.retire(
        entry_id,
        reason=request.reason,
        classification=request.classification,
        retired_by=request.retired_by,
    )
    return MaintenanceDeadLetterRetireResponse.from_entity(result)
