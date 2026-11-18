"""Routes for Obsidian backend runtime settings."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, status

from app.container import ApplicationContainer
from app.obsidian.application.vault.vault_lifecycle_service import (
    ObsidianVaultLifecycleService,
)
from app.obsidian.interface.schemas.obsidian.maintenance.obsidian_settings_schema import (
    ObsidianVaultSettingsUpdateRequest,
)
from app.obsidian.interface.schemas.obsidian.obsidian_vault_schema import (
    ObsidianStatusResponse,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import OBSIDIAN_ROUTE_EXCEPTION_MAPPING
from app.shared.type_validation.strict_json_body import model_validate_json_body

router = APIRouter(
    prefix="/obsidian/settings",
    tags=["obsidian"],
)


@router.put(
    "/vault",
    response_model=ObsidianStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Configure Obsidian vault destination",
    description=(
        "Persist the backend vault path/root used for future Alexandria "
        "Obsidian writes. Intended for the local Obsidian plugin settings pane."
    ),
)
@router_exception_status(OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
@inject
async def configure_obsidian_vault_settings(
    request: Annotated[
        ObsidianVaultSettingsUpdateRequest,
        Depends(model_validate_json_body(ObsidianVaultSettingsUpdateRequest)),
    ],
    service: Annotated[
        ObsidianVaultLifecycleService,
        Depends(Provide[ApplicationContainer.obsidian.vault_lifecycle_service]),
    ],
) -> ObsidianStatusResponse:
    """Apply runtime Obsidian vault settings.

    Args:
        request: Vault destination settings from an authorized local operator.
        service: Obsidian application service.

    Returns:
        Current vault/index status response.
    """
    result = await service.configure(request.to_command())
    return ObsidianStatusResponse.from_entity(result)
