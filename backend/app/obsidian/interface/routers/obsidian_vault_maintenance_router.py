"""Safe-move routes for Obsidian vault maintenance."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, status

from app.container import ApplicationContainer
from app.obsidian.application.service.vault.obsidian_vault_move_service import (
    ObsidianVaultMoveService,
)
from app.obsidian.interface.schemas.obsidian.maintenance.obsidian_vault_move_schema import (
    ObsidianVaultMoveApplyRequestSchema,
    ObsidianVaultMovePlanRequestSchema,
    ObsidianVaultMovePlanResponse,
    ObsidianVaultMoveReportResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import OBSIDIAN_ROUTE_EXCEPTION_MAPPING

router = APIRouter(prefix="/vault", tags=["obsidian"])


@router.post(
    "/move-plan",
    response_model=ObsidianVaultMovePlanResponse,
    status_code=status.HTTP_200_OK,
    summary="Plan safe Obsidian vault moves",
)
@router_exception_status(OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
@inject
async def plan_obsidian_vault_moves(
    request: ObsidianVaultMovePlanRequestSchema,
    service: Annotated[
        ObsidianVaultMoveService,
        Depends(Provide[ApplicationContainer.obsidian.vault_move_service]),
    ],
) -> ObsidianVaultMovePlanResponse:
    """Build a dry-run safe move plan without mutating the vault.

    Args:
        request: Validated move-plan request body.
        service: Obsidian vault move service.

    Returns:
        Dry-run move plan response.
    """
    plan = await service.plan(request.to_command())
    return ObsidianVaultMovePlanResponse.from_entity(plan)


@router.post(
    "/apply-moves",
    response_model=ObsidianVaultMoveReportResponse,
    status_code=status.HTTP_200_OK,
    summary="Apply safe Obsidian vault moves",
)
@router_exception_status(OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
@inject
async def apply_obsidian_vault_moves(
    request: ObsidianVaultMoveApplyRequestSchema,
    service: Annotated[
        ObsidianVaultMoveService,
        Depends(Provide[ApplicationContainer.obsidian.vault_move_service]),
    ],
) -> ObsidianVaultMoveReportResponse:
    """Apply a validated move plan, reindex, verify, and write reports.

    Args:
        request: Validated move-apply request body.
        service: Obsidian vault move service.

    Returns:
        Applied move report response.
    """
    report = await service.apply(request.to_command())
    return ObsidianVaultMoveReportResponse.from_entity(report)


__all__ = ["router"]
