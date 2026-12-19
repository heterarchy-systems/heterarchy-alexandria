"""MCP registration for high-level Obsidian relation mutation."""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer

from app.mcp_server.tools.mcp_backend_gateway import McpBackendGateway
from app.mcp_server.tools.tool_errors import backend_errors_for_client
from app.obsidian.interface.schemas.obsidian.obsidian_relation_schema import (
    ObsidianRelateRequestSchema,
    ObsidianRelateResponse,
)
from app.shared.type_validation.strict_json_arg import json_mode_arg


def register_obsidian_relation_tools(
    server: MCPServer,
    gateway: McpBackendGateway,
) -> None:
    """Register the single high-level relation tool.

    Args:
        server: MCPServer server receiving tool registrations.
        gateway: Backend tool gateway used by tool callbacks.
    """

    @server.tool(name="alexandria_relate")
    async def _tool_relate(
        request: Annotated[
            ObsidianRelateRequestSchema,
            json_mode_arg(ObsidianRelateRequestSchema),
        ],
    ) -> ObsidianRelateResponse:
        """Relate two existing notes and verify source, index, and graph state.

        Args:
            request: Validated relation mutation request.

        Returns:
            Relation mutation and verification response.
        """
        with backend_errors_for_client():
            return await gateway.relate(request)
