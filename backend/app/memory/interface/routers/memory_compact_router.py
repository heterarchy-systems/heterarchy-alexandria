"""Routes for Memory Compact artifacts."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Query, Response, status

from app.container import ApplicationContainer
from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
    ContextEmbeddingMaintenanceService,
)
from app.memory.application.memory_compacts.lifecycle.current_compact_gates import (
    CurrentCompactRagGatePass,
    current_compact_freshness_warnings,
    require_rag_healthy_for_current,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryCompactStatus,
)
from app.memory.interface.schemas.memory_compact.memory_compact_review_schema import (
    MemoryCompactDraftEditRequest,
    MemoryCompactMarkCurrentRequest,
    MemoryCompactReviewResponse,
)
from app.memory.interface.schemas.memory_compact.memory_compact_schema import (
    MemoryCompactCreateRequest,
    MemoryCompactListResponse,
    MemoryCompactRagGateResponse,
    MemoryCompactResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import (
    MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING,
)
from app.shared.schemas.datetime_schemas import AwareTimestamp
from app.shared.type_validation.strict_json_body import (
    model_validate_json_body,
    model_validate_optional_json_body,
)

router = APIRouter(prefix="/memory/compacts", tags=["memory-compacts"])


@router.get(
    "",
    response_model=MemoryCompactListResponse,
    status_code=status.HTTP_200_OK,
    summary="List Memory Compacts",
    description="List durable Memory Compact artifacts with optional project and status filters.",
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def list_memory_compacts(
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
    project: str | None = Query(default=None),
    compact_status: MemoryCompactStatus | None = Query(default=None, alias="status"),
    covered_after: AwareTimestamp | None = Query(default=None),
    covered_before: AwareTimestamp | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> MemoryCompactListResponse:
    """List Memory Compact artifacts.

    Args:
        project: Project filter.
        compact_status: Lifecycle status filter.
        covered_after: Coverage-overlap lower bound.
        covered_before: Coverage-overlap upper bound.
        limit: Maximum number of rows to return.
        offset: Number of rows to skip.
        service: Memory Compact application service.

    Returns:
        Paginated Memory Compact response.
    """
    items, total = await service.list_compacts(
        project=project,
        status=compact_status,
        covered_after=covered_after,
        covered_before=covered_before,
        limit=limit,
        offset=offset,
    )
    return MemoryCompactListResponse(
        items=[MemoryCompactResponse.from_entity(item) for item in items],
        total=total,
    )


@router.get(
    "/current",
    response_model=MemoryCompactResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current Memory Compact",
    description="Read the CURRENT Memory Compact for a project or the default project.",
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def get_current_memory_compact(
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
    project: str | None = Query(default=None),
    max_compact_age_days: int = Query(default=30, ge=1, le=365_000),
) -> MemoryCompactResponse:
    """Read current Memory Compact for a project.

    Args:
        project: Optional project filter; None addresses the default project.
        max_compact_age_days: Maximum accepted age for freshness warnings.
        service: Memory Compact application service.

    Returns:
        Current Memory Compact response.
    """
    compact = await service.current(project=project)
    return MemoryCompactResponse.from_entity(
        compact,
        warnings=current_compact_freshness_warnings(compact, max_compact_age_days),
    )


@router.get(
    "/{compact_id}",
    response_model=MemoryCompactResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Memory Compact",
    description="Read one selected Memory Compact artifact by identifier.",
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def get_memory_compact(
    compact_id: str,
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
) -> MemoryCompactResponse:
    """Read one Memory Compact.

    Args:
        compact_id: Memory Compact identifier.
        service: Memory Compact application service.

    Returns:
        Selected Memory Compact response.
    """
    compact = await service.get(compact_id)
    return MemoryCompactResponse.from_entity(compact)


@router.post(
    "",
    response_model=MemoryCompactResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create Memory Compact",
    description="Create a durable Memory Compact artifact and optional source references.",
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def create_memory_compact(
    request: Annotated[
        MemoryCompactCreateRequest,
        Depends(model_validate_json_body(MemoryCompactCreateRequest)),
    ],
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
    maintenance_service: Annotated[
        ContextEmbeddingMaintenanceService,
        Depends(Provide[ApplicationContainer.memory.context_maintenance_service]),
    ],
) -> MemoryCompactResponse:
    """Create a Memory Compact artifact.

    Args:
        request: Public Memory Compact creation payload.
        service: Memory Compact application service.
        maintenance_service: Context/RAG service for the CURRENT healthy gate.

    Returns:
        Created Memory Compact response.
    """
    rag_gate = None
    if request.status == MemoryCompactStatus.CURRENT:
        rag_gate = _rag_gate_response(
            await require_rag_healthy_for_current(maintenance_service)
        )
    compact = await service.create(request.to_create())
    return MemoryCompactResponse.from_entity(compact, rag_gate=rag_gate)


@router.post(
    "/{compact_id}/mark-current",
    response_model=MemoryCompactResponse,
    status_code=status.HTTP_200_OK,
    summary="Mark Memory Compact current",
    description="Promote one compact to CURRENT and supersede the prior current compact for that project.",
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def mark_memory_compact_current(
    compact_id: str,
    request: Annotated[
        MemoryCompactMarkCurrentRequest | None,
        Depends(model_validate_optional_json_body(MemoryCompactMarkCurrentRequest)),
    ],
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
    maintenance_service: Annotated[
        ContextEmbeddingMaintenanceService,
        Depends(Provide[ApplicationContainer.memory.context_maintenance_service]),
    ],
) -> MemoryCompactResponse:
    """Mark one compact as current.

    Args:
        compact_id: Memory Compact identifier.
        request: Optional reviewed-receipt fence for the promotion.
        service: Memory Compact application service.
        maintenance_service: Context/RAG service for the CURRENT healthy gate.

    Returns:
        Updated current Memory Compact response.
    """
    rag_gate = _rag_gate_response(
        await require_rag_healthy_for_current(maintenance_service)
    )
    compact = await service.mark_current(
        compact_id,
        expected_review_hash=None if request is None else request.expected_review_hash,
    )
    return MemoryCompactResponse.from_entity(compact, rag_gate=rag_gate)


@router.post(
    "/{compact_id}/review",
    response_model=MemoryCompactReviewResponse,
    status_code=status.HTTP_200_OK,
    summary="Review Memory Compact quality",
    description=(
        "Run the quality rubric and return item scores, verdict, "
        "missing refs, contradictions, stale reasons, and recommended actions."
    ),
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def review_memory_compact(
    compact_id: str,
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
) -> MemoryCompactReviewResponse:
    """Review one Memory Compact against the quality rubric.

    Args:
        compact_id: Memory Compact identifier.
        service: Memory Compact application service.

    Returns:
        Structured quality review result; current sources are read server-side.
    """
    result = await service.review(compact_id)
    return MemoryCompactReviewResponse.from_result(result)


@router.delete(
    "/{compact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete Memory Compact",
    description=(
        "Hard delete a Memory Compact and its durable source references. "
        "Requires the explicit confirm=true query parameter."
    ),
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def delete_memory_compact(
    compact_id: str,
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
    confirm: bool = Query(
        default=False,
        description="Explicit hard-delete confirmation; deletion is refused without it.",
    ),
) -> Response:
    """Hard delete one Memory Compact.

    Args:
        compact_id: Memory Compact identifier.
        service: Memory Compact application service.
        confirm: Explicit hard-delete confirmation flag.

    Returns:
        Empty HTTP 204 response.
    """
    await service.delete(compact_id, confirm=confirm)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{compact_id}/archive",
    response_model=MemoryCompactResponse,
    status_code=status.HTTP_200_OK,
    summary="Archive Memory Compact",
    description="Archive a Memory Compact without deleting its durable source references.",
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def archive_memory_compact(
    compact_id: str,
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
) -> MemoryCompactResponse:
    """Archive one Memory Compact.

    Args:
        compact_id: Memory Compact identifier.
        service: Memory Compact application service.

    Returns:
        Archived Memory Compact response.
    """
    compact = await service.archive(compact_id)
    return MemoryCompactResponse.from_entity(compact)


@router.post("/{compact_id}/draft", response_model=MemoryCompactResponse)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def edit_memory_compact_draft(
    compact_id: str,
    request: Annotated[
        MemoryCompactDraftEditRequest,
        Depends(model_validate_json_body(MemoryCompactDraftEditRequest)),
    ],
    service: Annotated[
        MemoryCompactService,
        Depends(Provide[ApplicationContainer.memory.memory_compact_service]),
    ],
) -> MemoryCompactResponse:
    """Replace only an unchanged DRAFT; prior CURRENT remains untouched.

    Args:
        compact_id: Canonical draft identity.
        request: Final semantic body and prior read fence.
        service: Existing Compact lifecycle owner.

    Returns:
        Edited draft with invalidated review evidence.
    """
    compact = await service.edit_draft(
        compact_id, request.markdown_body, request.expected_draft_hash
    )
    return MemoryCompactResponse.from_entity(compact)


def _rag_gate_response(
    gate: CurrentCompactRagGatePass,
) -> MemoryCompactRagGateResponse:
    """Map passed RAG gate evidence to its response schema."""
    return MemoryCompactRagGateResponse(
        gate_status="passed",
        checked_at=gate.checked_at,
        fingerprint=gate.fingerprint,
        warnings=list(gate.warnings),
    )
