"""Redis Streams maintenance job submission and status routes."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Query, status

from app.container import ApplicationContainer
from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterReader,
)
from app.operations.interface.routers.maintenance.dependencies import (
    _required_dead_letter_reader,
)
from app.operations.interface.routers.maintenance.route_exceptions import (
    MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING,
)
from app.operations.interface.schemas.operations.maintenance.dead_letter_inspection_schema import (
    MaintenanceDeadLetterListResponse,
    MaintenanceDeadLetterResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status

router = APIRouter(prefix="/operations/maintenance", tags=["operations"])


@router.get(
    path="/dead-letters",
    response_model=MaintenanceDeadLetterListResponse,
    status_code=status.HTTP_200_OK,
    summary="List dead-letter maintenance jobs",
    description=(
        "Read the newest terminal job failures recorded by the bounded "
        "maintenance worker without mutating the dead-letter stream."
    ),
)
@router_exception_status(MAINTENANCE_QUEUE_ROUTE_EXCEPTION_MAPPING)
@inject
async def list_maintenance_dead_letters(
    dead_letter_reader: Annotated[
        MaintenanceDeadLetterReader | None,
        Depends(Provide[ApplicationContainer.maintenance_dead_letter_reader]),
    ],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> MaintenanceDeadLetterListResponse:
    """Return the newest dead-letter entries.

    Args:
        dead_letter_reader: Injected maintenance DLQ reader port.
        limit: Maximum number of entries to return.

    Returns:
        Operator-visible bounded dead-letter listing response.
    """
    reader = _required_dead_letter_reader(dead_letter_reader)
    entries = await reader.list_dead_letters(limit)
    return MaintenanceDeadLetterListResponse(
        entries=tuple(
            MaintenanceDeadLetterResponse.from_entity(entry) for entry in entries
        )
    )
