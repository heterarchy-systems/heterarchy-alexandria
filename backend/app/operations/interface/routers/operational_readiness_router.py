"""Routes for operational readiness diagnostics."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Query, status

from app.container import ApplicationContainer
from app.operations.application.readiness.operational_readiness_service import (
    OperationalReadinessService,
)
from app.operations.application.steward.memory_steward_compact_service import (
    MemoryStewardCompactService,
)
from app.operations.interface.schemas.operations.operational_readiness_detail_schema import (
    OperationalReadinessSnapshotResponse,
)
from app.operations.interface.schemas.operations.steward.memory_steward_compact_schema import (
    MemoryStewardCompactRefreshRequest,
    ReadinessToolOutputPayload,
    RefreshCurrentCompactOutputPayload,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import (
    MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING,
)
from app.shared.type_validation.strict_json_body import model_validate_json_body

router = APIRouter(prefix="/operations", tags=["operations"])


@router.get(
    "/readiness",
    response_model=OperationalReadinessSnapshotResponse,
    status_code=status.HTTP_200_OK,
    summary="Get operational readiness",
    description=(
        "Return read-only database, vault, and RAG readiness plus a separate "
        "non-blocking canonical data-integrity status."
    ),
)
@inject
async def operational_readiness(
    service: Annotated[
        OperationalReadinessService,
        Depends(Provide[ApplicationContainer.operational_readiness_service]),
    ],
) -> OperationalReadinessSnapshotResponse:
    """Return the current operational readiness snapshot.

    Args:
        service: Request-scoped operational readiness application service.

    Returns:
        Read-only operational readiness response.
    """
    snapshot = await service.snapshot()
    return OperationalReadinessSnapshotResponse.from_entity(snapshot)


@router.get(
    "/memory-steward/readiness",
    response_model=ReadinessToolOutputPayload,
    status_code=status.HTTP_200_OK,
    summary="Get Memory Steward compact readiness",
    description=(
        "Compose RAG dependency health, CURRENT Memory Compact freshness, and "
        "rubric review status in a single in-process backend call."
    ),
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def memory_steward_readiness(
    service: Annotated[
        MemoryStewardCompactService,
        Depends(Provide[ApplicationContainer.memory_steward_compact_service]),
    ],
    project: str | None = Query(default=None),
    max_compact_age_days: int = Query(default=30, ge=1, le=365_000),
) -> ReadinessToolOutputPayload:
    """Return composed Memory Steward compact readiness.

    Args:
        service: Request-scoped Memory Steward compact service.
        project: Optional project scope filter.
        max_compact_age_days: Maximum acceptable compact age in days.

    Returns:
        Readiness summary payload.
    """
    return await service.readiness(
        project=project,
        max_compact_age_days=max_compact_age_days,
    )


@router.post(
    "/memory-steward/refresh-current-compact",
    response_model=RefreshCurrentCompactOutputPayload,
    status_code=status.HTTP_200_OK,
    summary="Plan or apply Memory Steward CURRENT compact refresh",
    description=(
        "Evaluate compact readiness and plan or create a replacement CURRENT "
        "or DRAFT Memory Compact in a single in-process backend call."
    ),
)
@router_exception_status(MEMORY_COMPACT_ROUTE_EXCEPTION_MAPPING)
@inject
async def memory_steward_refresh_current_compact(
    request: Annotated[
        MemoryStewardCompactRefreshRequest,
        Depends(model_validate_json_body(MemoryStewardCompactRefreshRequest)),
    ],
    service: Annotated[
        MemoryStewardCompactService,
        Depends(Provide[ApplicationContainer.memory_steward_compact_service]),
    ],
) -> RefreshCurrentCompactOutputPayload:
    """Plan or apply a CURRENT Memory Compact refresh.

    Args:
        request: Validated refresh options and optional source/template inputs.
        service: Request-scoped Memory Steward compact service.

    Returns:
        Refresh plan, optional created compact, and post-refresh readiness.
    """
    return await service.refresh_current_compact(
        project=request.project,
        max_compact_age_days=request.max_compact_age_days,
        apply=request.apply,
        force=request.force,
        covered_to=request.covered_to,
        draft_only=request.draft_only,
        source_refs=request.source_refs,
        semantic_template=request.semantic_template,
        final_markdown=request.final_markdown,
    )
