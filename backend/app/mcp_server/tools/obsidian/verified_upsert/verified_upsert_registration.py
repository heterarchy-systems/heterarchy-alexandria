"""Register agent-facing logical verified-upsert MCP tool."""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.obsidian.verified_upsert.verified_upsert_backend_gateway import (
    alexandria_verified_upsert,
)
from app.obsidian.interface.schemas.obsidian.obsidian_verified_upsert_schema import (
    ObsidianVerifiedUpsertRequestSchema,
    ObsidianVerifiedUpsertResponse,
)
from app.shared.type_validation.strict_json_arg import json_mode_arg


def register_verified_upsert_tools(
    server: MCPServer,
    api_client: AlexandriaApiClient,
) -> None:
    """Register the high-level verified upsert MCP tool.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by tool callbacks.
    """

    @server.tool(name="alexandria_verified_upsert")
    async def _tool_verified_upsert(
        request: Annotated[
            ObsidianVerifiedUpsertRequestSchema,
            json_mode_arg(ObsidianVerifiedUpsertRequestSchema),
        ],
    ) -> ObsidianVerifiedUpsertResponse:
        """Persist one logical note with readback and replay verification.

        Args:
            request: Validated logical verified-upsert request.

        Returns:
            Verified upsert receipt with readback and index proof.
        """
        return await alexandria_verified_upsert(api_client, request)
