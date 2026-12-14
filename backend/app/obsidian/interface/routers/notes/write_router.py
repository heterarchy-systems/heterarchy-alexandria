"""Obsidian note write and exact-span body patch routes."""

from typing import Annotated

from dependency_injector.wiring import (
    Provide,
    inject,
)
from fastapi import (
    APIRouter,
    Depends,
    Request,
    status,
)
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from app.container import ApplicationContainer
from app.obsidian.application.notes.writing.obsidian_note_body_patch import (
    ObsidianNoteBodyPatcher,
)
from app.obsidian.application.service.notes.obsidian_note_service import (
    ObsidianNoteService,
)
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianWriteMode
from app.obsidian.interface.schemas.obsidian.notes.obsidian_note_schema import (
    ObsidianNoteWriteResponse,
    ObsidianWriteNoteRequest,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_source_schema import (
    ObsidianBodyPatchRequest,
    ObsidianBodyPatchResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import OBSIDIAN_SAVE_ROUTE_EXCEPTION_MAPPING
from app.shared.serialization.orjson_codec import loads_json
from app.shared.type_validation.strict_json_body import model_validate_json_body

router = APIRouter()


async def _validate_note_update_json_body(
    request: Request,
) -> ObsidianWriteNoteRequest | ObsidianBodyPatchRequest:
    """Validate an update request body as either a body patch or full note write.

    Args:
        request: Incoming FastAPI HTTP request.

    Returns:
        Validated ObsidianBodyPatchRequest when ``replacements`` is present,
        otherwise a validated ObsidianWriteNoteRequest.

    Raises:
        RequestValidationError: If the request body fails strict JSON validation.
    """
    raw_body = await request.body()
    try:
        decoded = loads_json(raw_body)
    except ValueError:
        decoded = None
    is_body_patch = isinstance(decoded, dict) and "replacements" in decoded
    try:
        if is_body_patch:
            return ObsidianBodyPatchRequest.model_validate_json(raw_body)
        return ObsidianWriteNoteRequest.model_validate_json(raw_body)
    except ValidationError as exc:
        errors = exc.errors()
        for error in errors:
            error["loc"] = ("body", *error["loc"])
        raise RequestValidationError(errors) from exc


async def _write_obsidian_note(
    request: ObsidianWriteNoteRequest,
    note_service: ObsidianNoteService,
    write_mode: ObsidianWriteMode,
) -> ObsidianNoteWriteResponse:
    """Write obsidian note.

    Args:
        request: Validated request for this operation.
        note_service: Canonical note mutation owner.
        write_mode: Write mode used by this operation.

    Returns:
        ObsidianNoteWriteResponse result produced by write obsidian note.
    """
    result = await note_service.write_note(command=request.to_write_command(write_mode))
    return ObsidianNoteWriteResponse.from_entity(result)


@router.post(
    "/notes/create",
    response_model=ObsidianNoteWriteResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an Obsidian note",
    description="Create only; fail before mutation when the exact id or path exists.",
)
@router_exception_status(OBSIDIAN_SAVE_ROUTE_EXCEPTION_MAPPING)
@inject
async def create_obsidian_note(
    request: Annotated[
        ObsidianWriteNoteRequest,
        Depends(model_validate_json_body(ObsidianWriteNoteRequest)),
    ],
    service: Annotated[
        ObsidianNoteService,
        Depends(Provide[ApplicationContainer.obsidian.note_service]),
    ],
) -> ObsidianNoteWriteResponse:
    """Create one canonical note with exact identity semantics.

    Args:
        request: Value supplied to create_obsidian_note.
        service: Value supplied to create_obsidian_note.

    Returns:
        Result produced by create_obsidian_note.
    """
    return await _write_obsidian_note(
        request=request,
        note_service=service,
        write_mode=ObsidianWriteMode.CREATE,
    )


@router.post(
    "/notes/update",
    response_model=ObsidianNoteWriteResponse | ObsidianBodyPatchResponse,
    status_code=status.HTTP_200_OK,
    summary="Update, upsert, or body-patch an Obsidian note",
    description=(
        "Update by exact id or path (or create when upsert=true), or apply bounded "
        "exact body replacements behind a raw-source hash CAS when replacements are "
        "supplied; never move a note implicitly."
    ),
)
@router_exception_status(OBSIDIAN_SAVE_ROUTE_EXCEPTION_MAPPING)
@inject
async def update_obsidian_note(
    request: Annotated[
        ObsidianWriteNoteRequest | ObsidianBodyPatchRequest,
        Depends(_validate_note_update_json_body),
    ],
    service: Annotated[
        ObsidianNoteService,
        Depends(Provide[ApplicationContainer.obsidian.note_service]),
    ],
    body_patcher: Annotated[
        ObsidianNoteBodyPatcher,
        Depends(Provide[ApplicationContainer.obsidian.note_body_patcher]),
    ],
) -> ObsidianNoteWriteResponse | ObsidianBodyPatchResponse:
    """Update, upsert, or exact-span body-patch one canonical note.

    Args:
        request: Validated full-note write request or exact-span body patch request.
        service: Canonical note write service.
        body_patcher: Bounded exact-span body patch service.

    Returns:
        Full-note write receipt or body-patch evidence receipt.
    """
    if isinstance(request, ObsidianBodyPatchRequest):
        result = await body_patcher.patch_note_body(
            path=request.path,
            expected_content_hash=request.expected_content_hash,
            replacements=tuple(
                (replacement.old_text, replacement.new_text)
                for replacement in request.replacements
            ),
        )
        return ObsidianBodyPatchResponse.from_entity(result)
    return await _write_obsidian_note(
        request=request,
        note_service=service,
        write_mode=(
            ObsidianWriteMode.UPSERT if request.upsert else ObsidianWriteMode.UPDATE
        ),
    )
