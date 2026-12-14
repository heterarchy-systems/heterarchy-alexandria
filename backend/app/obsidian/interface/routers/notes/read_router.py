"""Obsidian unified note read routes."""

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
from app.obsidian.interface.schemas.obsidian.notes.obsidian_source_schema import (
    ObsidianNoteRawReadResponse,
)
from app.platform.middleware.database_session import mark_database_transaction_read_only
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError
from app.shared.exceptions.route_exceptions import OBSIDIAN_ROUTE_EXCEPTION_MAPPING

router = APIRouter()


@router.get(
    "/notes",
    response_model=ObsidianNoteResponse | ObsidianNoteRawReadResponse,
    status_code=status.HTTP_200_OK,
    summary="Read Obsidian note by selector or raw mode",
    description=(
        "Read one Alexandria-managed note by vault-relative path or stable id, "
        "or read exact raw source bytes and parse diagnostics when raw=true."
    ),
)
@router_exception_status(OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
@inject
async def read_obsidian_note_by_selector(
    request: Request,
    service: Annotated[
        ObsidianNoteReader,
        Depends(Provide[ApplicationContainer.obsidian.note_reader]),
    ],
    path: str | None = Query(default=None, min_length=1),
    note_id: str | None = Query(default=None, min_length=1),
    raw: bool = Query(default=False),
) -> ObsidianNoteResponse | ObsidianNoteRawReadResponse:
    """Read one Obsidian note in parsed or raw mode by path or note_id.

    Args:
        request: Read-only HTTP request whose projection transaction is discarded.
        service: Obsidian note reading service.
        path: Optional vault-relative Markdown path.
        note_id: Optional stable note id.
        raw: Return raw source bytes and bounded parse diagnostics when True.

    Returns:
        Parsed note response or raw note read response.

    Raises:
        ObsidianValidationError: When neither or both selectors are supplied for parsed reads.
    """
    mark_database_transaction_read_only(request)
    if raw:
        raw_read = await service.read_note_raw(path=path, note_id=note_id)
        return ObsidianNoteRawReadResponse.from_entity(raw_read)
    if path is None and note_id is None:
        raise ObsidianValidationError("path or note_id is required")
    if path is not None and note_id is not None:
        raise ObsidianValidationError("Provide either path or note_id, not both")
    if path is not None:
        note = await service.read_note_by_path(relative_path=path)
        return ObsidianNoteResponse.from_entity(note)
    if note_id is None:
        raise ObsidianValidationError("path or note_id is required")
    note = await service.read_note(note_id=note_id)
    return ObsidianNoteResponse.from_entity(note)


@router.get(
    "/notes/{note_id}",
    response_model=ObsidianNoteResponse,
    status_code=status.HTTP_200_OK,
    summary="Read Obsidian note",
    description="Read one Alexandria-managed note by stable id.",
)
@router_exception_status(OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
@inject
async def read_obsidian_note(
    note_id: str,
    request: Request,
    service: Annotated[
        ObsidianNoteReader,
        Depends(Provide[ApplicationContainer.obsidian.note_reader]),
    ],
) -> ObsidianNoteResponse:
    """Read one Obsidian note by id.

    Args:
        note_id: Stable note id.
        request: Read-only HTTP request whose projection transaction is discarded.
        service: Obsidian application service.

    Returns:
        Note response.
    """
    mark_database_transaction_read_only(request)
    note = await service.read_note(note_id=note_id)
    return ObsidianNoteResponse.from_entity(note)
