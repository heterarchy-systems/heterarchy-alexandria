"""Register agent-facing logical verified-upsert MCP tool."""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer

from app.mcp_server.tools.mcp_backend_gateway import McpBackendGateway
from app.mcp_server.tools.tool_errors import backend_errors_for_client
from app.obsidian.interface.schemas.obsidian.obsidian_verified_upsert_schema import (
    ObsidianVerifiedUpsertRequestSchema,
    ObsidianVerifiedUpsertResponse,
)
from app.shared.type_validation.strict_json_arg import json_mode_arg


def register_verified_upsert_tools(
    server: MCPServer,
    gateway: McpBackendGateway,
) -> None:
    """Register the high-level verified upsert MCP tool.

    Args:
        server: MCPServer server receiving tool registrations.
        gateway: Backend tool gateway used by tool callbacks.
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
        with backend_errors_for_client():
            return await gateway.verified_upsert(request)
