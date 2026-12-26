"""Obsidian raw source and frontmatter repair route."""

from typing import Annotated

from dependency_injector.wiring import (
    Provide,
    inject,
)
from fastapi import (
    APIRouter,
    Depends,
    status,
)
from pydantic import TypeAdapter

from app.container import ApplicationContainer
from app.obsidian.application.notes.writing.obsidian_note_repair import (
    ObsidianNoteRepair,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_note_schema import (
    ObsidianNoteResponse,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_source_schema import (
    ObsidianFrontmatterNoteRepairRequest,
    ObsidianFrontmatterRepairResponse,
    ObsidianNoteRepairRequest,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import OBSIDIAN_ROUTE_EXCEPTION_MAPPING
from app.shared.type_validation.strict_json_body import type_adapter_json_body

router = APIRouter()
_NOTE_REPAIR_REQUEST_ADAPTER: TypeAdapter[ObsidianNoteRepairRequest] = TypeAdapter(
    ObsidianNoteRepairRequest
)


@router.post(
    "/notes/repair",
    response_model=ObsidianNoteResponse | ObsidianFrontmatterRepairResponse,
    status_code=status.HTTP_200_OK,
    summary="Repair Obsidian note raw source or frontmatter",
    description=(
        "Replace one note's raw Markdown or frontmatter block after a byte-hash "
        "CAS check and parse validation, preserving durable body bytes when "
        "repairing frontmatter only."
    ),
)
@router_exception_status(OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
@inject
async def repair_obsidian_note(
    request: Annotated[
        ObsidianNoteRepairRequest,
        Depends(type_adapter_json_body(_NOTE_REPAIR_REQUEST_ADAPTER)),
    ],
    service: Annotated[
        ObsidianNoteRepair,
        Depends(Provide[ApplicationContainer.obsidian.note_repair_service]),
    ],
) -> ObsidianNoteResponse | ObsidianFrontmatterRepairResponse:
    """Repair one note's raw source or frontmatter with CAS and parse guards.

    Args:
        request: Repair request body with current hash and raw or frontmatter replacement.
        service: Obsidian application service.

    Returns:
        Repaired note response for raw repairs or frontmatter repair hash evidence.

    Raises:
        ValueError: When neither raw_content nor replacement_frontmatter is present.
    """
    if isinstance(request, ObsidianFrontmatterNoteRepairRequest):
        result = await service.repair_note_frontmatter(
            path=request.path,
            expected_content_hash=request.expected_content_hash,
            replacement_frontmatter=request.replacement_frontmatter,
        )
        return ObsidianFrontmatterRepairResponse.from_entity(result)
    note = await service.repair_note_raw(
        path=request.path,
        expected_content_hash=request.expected_content_hash,
        raw_content=request.raw_content,
    )
    return ObsidianNoteResponse.from_entity(note)
