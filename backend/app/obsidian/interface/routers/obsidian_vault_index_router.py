"""Vault index rebuild route for Obsidian-backed Alexandria storage."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, status

from app.container import ApplicationContainer
from app.obsidian.application.service.vault.obsidian_vault_reindex_service import (
    ObsidianVaultReindexService,
)
from app.obsidian.interface.schemas.obsidian.obsidian_vault_schema import (
    ObsidianReindexResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import (
    OBSIDIAN_ROUTE_EXCEPTION_MAPPING,
)

router = APIRouter()


@router.post(
    "/index/rebuild",
    response_model=ObsidianReindexResponse,
    status_code=status.HTTP_200_OK,
    summary="Reindex Obsidian vault",
    description=(
        "Scan Alexandria Markdown notes, rebuild the relational search cache, "
        "then refresh the PostgreSQL graph projection."
    ),
)
@router_exception_status(OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
@inject
async def reindex_obsidian_vault(
    service: Annotated[
        ObsidianVaultReindexService,
        Depends(Provide[ApplicationContainer.obsidian.vault_reindex_service]),
    ],
) -> ObsidianReindexResponse:
    """Rebuild the Obsidian index cache.

    Args:
        service: Obsidian application service.

    Returns:
        Reindex summary response.
    """
    result = await service.rebuild()
    return ObsidianReindexResponse.from_reindex_report(result)
