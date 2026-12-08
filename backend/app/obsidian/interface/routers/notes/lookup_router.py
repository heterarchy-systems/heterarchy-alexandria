"""Obsidian exact-path lookup route."""

from typing import Annotated

from dependency_injector.wiring import (
    Provide,
    inject,
)
from fastapi import (
    APIRouter,
    Depends,
    Query,
    Request,
    status,
)

from app.container import ApplicationContainer
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_note_schema import (
    ObsidianNoteResponse,
)
from app.platform.middleware.database_session import mark_database_transaction_read_only
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import OBSIDIAN_ROUTE_EXCEPTION_MAPPING

router = APIRouter()


@router.get(
    "/notes/by-path",
    response_model=ObsidianNoteResponse,
    status_code=status.HTTP_200_OK,
    summary="Read Obsidian note by path",
    description="Read one Alexandria-managed note by vault-relative path.",
)
@router_exception_status(OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
@inject
async def read_obsidian_note_by_path(
    request: Request,
    service: Annotated[
        ObsidianNoteReader,
        Depends(Provide[ApplicationContainer.obsidian.note_reader]),
    ],
    path: str = Query(min_length=1),
) -> ObsidianNoteResponse:
    """Read one Obsidian note by path.

    Args:
        request: Read-only HTTP request whose projection transaction is discarded.
        service: Obsidian application service.
        path: Vault-relative path.

    Returns:
        Note response.
    """
    mark_database_transaction_read_only(request)
    note = await service.read_note_by_path(relative_path=path)
    return ObsidianNoteResponse.from_entity(note)
