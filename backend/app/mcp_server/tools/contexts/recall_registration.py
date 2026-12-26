"""Register the high-level agent-facing recall MCP tool."""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer

from app.mcp_server.tools.mcp_backend_gateway import McpBackendGateway
from app.mcp_server.tools.tool_errors import backend_errors_for_client
from app.memory.interface.schemas.context.recall_request_schema import (
    RecallRequestSchema,
)
from app.memory.interface.schemas.context.recall_response_schema import (
    RecallResponseSchema,
)
from app.shared.type_validation.strict_json_arg import json_mode_arg


def register_high_level_recall_tool(
    server: MCPServer,
    gateway: McpBackendGateway,
) -> None:
    """Register one high-level recall tool on the MCP server.

    Args:
        server: MCPServer server receiving tool registrations.
        gateway: Backend tool gateway used by tool callbacks.
    """

    @server.tool(name="alexandria_recall")
    async def _tool_recall(
        request: Annotated[
            RecallRequestSchema,
            json_mode_arg(RecallRequestSchema),
        ],
    ) -> RecallResponseSchema:
        """Use exact_only for one source, AUTO strategy for links.

        VECTOR_ONLY may return unverified leads. Check outcome and original sources.

        Args:
            request: Validated high-level recall request payload.

        Returns:
            Typed recall response with provenance and diagnostics.
        """
        with backend_errors_for_client():
            return await gateway.recall(request)
