"""Context Vault routes."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Query, status

from app.container import ApplicationContainer
from app.memory.application.contexts.records.context_record_lifecycle_service import (
    ContextRecordLifecycleService,
)
from app.memory.application.contexts.records.context_record_query_service import (
    ContextRecordQueryService,
)
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextScope,
)
from app.memory.interface.schemas.context.context_mapping import context_payload
from app.memory.interface.schemas.context.context_schema import (
    ContextListResponse,
    ContextResponse,
    ContextSupersedeRequest,
    ContextSupersedeResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import CONTEXT_ROUTE_EXCEPTION_MAPPING
from app.shared.schemas.datetime_schemas import AwareTimestamp
from app.shared.type_validation.strict_json_body import model_validate_json_body

router = APIRouter(prefix="/memory/contexts", tags=["library-contexts"])


@router.get(
    "",
    response_model=ContextListResponse,
    status_code=status.HTTP_200_OK,
    description="List Context Vault entries.",
    summary="List contexts",
)
@router_exception_status(CONTEXT_ROUTE_EXCEPTION_MAPPING)
@inject
async def list_contexts(
    service: Annotated[
        ContextRecordQueryService,
        Depends(Provide[ApplicationContainer.memory.context_query_service]),
    ],
    kind: ContextKind | None = Query(default=None),
    project: str | None = Query(default=None),
    scope: ContextScope | None = Query(default=None),
    workspace_id: str | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    user_id: str | None = Query(default=None),
    session_id: str | None = Query(default=None),
    source_agent: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    created_after: AwareTimestamp | None = Query(default=None),
    created_before: AwareTimestamp | None = Query(default=None),
    updated_after: AwareTimestamp | None = Query(default=None),
    updated_before: AwareTimestamp | None = Query(default=None),
    include_archived: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> ContextListResponse:
    """List contexts.

    Args:
        kind: Optional context kind filter.
        project: Optional project filter.
        scope: Optional context scope filter.
        workspace_id: Optional workspace filter.
        agent_id: Optional agent filter.
        user_id: Optional user filter.
        session_id: Optional session filter.
        source_agent: Optional source-agent filter.
        tag: Optional tag filter.
        created_after: Optional inclusive created-at lower bound.
        created_before: Optional inclusive created-at upper bound.
        updated_after: Optional inclusive updated-at lower bound.
        updated_before: Optional inclusive updated-at upper bound.
        include_archived: Whether archived entries are included.
        limit: Maximum returned entries.
        offset: Pagination offset.
        service: Context application service.

    Returns:
        Paginated context response.
    """
    items, total = await service.list_contexts(
        limit=limit,
        offset=offset,
        kind=kind,
        project=project,
        scope=scope,
        workspace_id=workspace_id,
        agent_id=agent_id,
        user_id=user_id,
        session_id=session_id,
        source_agent=source_agent,
        tag=tag,
        created_after=created_after,
        created_before=created_before,
        updated_after=updated_after,
        updated_before=updated_before,
        include_archived=include_archived,
    )
    response = ContextListResponse.model_validate(
        {"items": [context_payload(item) for item in items], "total": total}
    )
    return response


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
