"""Register Context RAG status MCP tool."""

from __future__ import annotations

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.contexts.context_backend_gateway import alexandria_rag_status
from app.shared.types.extra_types import JSONValue


def register_context_lifecycle_tools(
    server: MCPServer, api_client: AlexandriaApiClient
) -> None:
    """Register Context RAG health status MCP tool.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by tool callbacks.
    """

    @server.tool(name="alexandria_rag_status")
    async def _tool_rag_status() -> JSONValue:
        """Read Context RAG FTS, vector, and embedding health status.

        Returns:
            Backend RAG health response.
        """
        return await alexandria_rag_status(api_client)
