"""Register canonical Obsidian note read MCP tool."""

from __future__ import annotations

from mcp.server import MCPServer

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.obsidian.obsidian_backend_gateway import (
    ObsidianNoteReadGateway,
)
from app.shared.types.extra_types import JSONValue


def register_obsidian_note_tools(
    server: MCPServer, api_client: AlexandriaApiClient
) -> None:
    """Register the Obsidian single-note read MCP tool.

    Args:
        server: MCPServer server receiving tool registrations.
        api_client: Backend HTTP API client used by tool callbacks.
    """

    @server.tool(name="alexandria_read_note")
    async def _tool_read_note(
        note_id: str | None = None,
        path: str | None = None,
        raw: bool = False,
    ) -> JSONValue:
        """Read one Alexandria-managed Obsidian note by id or path (`raw=True` for raw bytes).

        Args:
            note_id: Canonical note identifier, if reading by id.
            path: Vault-relative Markdown path, if reading by path.
            raw: Read exact raw source even when frontmatter fails to parse.

        Returns:
            Parsed note payload, or raw Markdown bytes and hash when ``raw=True``.
        """
        if raw:
            return await ObsidianNoteReadGateway.read_note_raw(
                api_client, note_id, path
            )
        return await ObsidianNoteReadGateway.read_note(api_client, note_id, path)
