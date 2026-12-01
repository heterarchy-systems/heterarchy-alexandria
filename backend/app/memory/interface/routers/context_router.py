"""Context Vault routes."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, status

from app.container import ApplicationContainer
from app.memory.application.contexts.records.context_record_lifecycle_service import (
    ContextRecordLifecycleService,
)
from app.memory.application.contexts.records.context_record_query_service import (
    ContextRecordQueryService,
)
from app.memory.interface.schemas.context.context_mapping import context_payload
from app.memory.interface.schemas.context.context_schema import (
    ContextResponse,
    ContextSupersedeRequest,
    ContextSupersedeResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import CONTEXT_ROUTE_EXCEPTION_MAPPING
from app.shared.type_validation.strict_json_body import model_validate_json_body

router = APIRouter(prefix="/memory/contexts", tags=["library-contexts"])


@router.get(
    "/{context_id}",
    response_model=ContextResponse,
    status_code=status.HTTP_200_OK,
    description="Read one Context Vault entry.",
    summary="Get context",
)
@router_exception_status(CONTEXT_ROUTE_EXCEPTION_MAPPING)
@inject
async def get_context(
    context_id: str,
    service: Annotated[
        ContextRecordQueryService,
        Depends(Provide[ApplicationContainer.memory.context_query_service]),
    ],
) -> ContextResponse:
    """Get one context.

    Args:
        context_id: Context identifier.
        service: Context application service.

    Returns:
        Stored context response.
    """
    context = await service.get(context_id)
    response = ContextResponse.model_validate(context_payload(context))
    return response


@router.post(
    "/{context_id}/archive",
    response_model=ContextResponse,
    status_code=status.HTTP_200_OK,
    description="Archive one canonical context without deleting its Markdown source.",
    summary="Archive context",
)
@router_exception_status(CONTEXT_ROUTE_EXCEPTION_MAPPING)
@inject
async def archive_context(
    context_id: str,
    service: Annotated[
        ContextRecordLifecycleService,
        Depends(Provide[ApplicationContainer.memory.context_lifecycle_service]),
    ],
) -> ContextResponse:
    """Archive one context.

    Args:
        context_id: Context identifier.
        service: Context application service.

    Returns:
        Archived context response.
    """
    context = await service.archive(context_id)
    response = ContextResponse.model_validate(context_payload(context))
    return response


@router.post(
    "/{context_id}/supersede",
    response_model=ContextSupersedeResponse,
    status_code=status.HTTP_200_OK,
    description="Link one canonical Context to an existing replacement Context.",
    summary="Supersede context",
)
@router_exception_status(CONTEXT_ROUTE_EXCEPTION_MAPPING)
@inject
async def supersede_context(
    context_id: str,
    request: Annotated[
        ContextSupersedeRequest,
        Depends(model_validate_json_body(ContextSupersedeRequest)),
    ],
    service: Annotated[
        ContextRecordLifecycleService,
        Depends(Provide[ApplicationContainer.memory.context_lifecycle_service]),
    ],
) -> ContextSupersedeResponse:
    """Link a canonical Context to its replacement.

    Args:
        context_id: Context identifier to supersede.
        request: Replacement Context request.
        service: Context application service.

    Returns:
        Superseded and replacement Context responses.
    """
    superseded, replacement = await service.supersede(
        context_id,
        request.replacement_context_id,
    )
    return ContextSupersedeResponse.model_validate(
        {
            "superseded": context_payload(superseded),
            "replacement": context_payload(replacement),
        }
    )
