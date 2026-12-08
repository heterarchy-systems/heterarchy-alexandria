"""Obsidian single-note read MCP HTTP gateway."""

from __future__ import annotations

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.tools.backend_gateway_policy import path_segment
from app.shared.types.extra_types import JSONObject, JSONValue


class ObsidianNoteReadGateway:
    """MCP HTTP gateway for single-note parsed and raw reads."""

    @staticmethod
    async def read_note(
        client: AlexandriaApiClient,
        note_id: str | None = None,
        path: str | None = None,
    ) -> JSONValue:
        """Read one Alexandria-managed Obsidian note by id or path.

        Args:
            client: Backend HTTP client.
            note_id: Stable note id.
            path: Vault-relative path.

        Returns:
            Backend note response.

        Raises:
            ValueError: If neither note_id nor path is provided.
        """
        if path is not None:
            return await client.get("/obsidian/notes/by-path", params={"path": path})
        if note_id is None:
            raise ValueError("note_id or path is required")
        return await client.get(f"/obsidian/notes/{path_segment(note_id)}")

    @staticmethod
    async def read_note_raw(
        client: AlexandriaApiClient,
        note_id: str | None = None,
        path: str | None = None,
    ) -> JSONValue:
        """Read one note's raw source even when its frontmatter fails to parse.

        Args:
            client: Backend HTTP client.
            note_id: Stable note id.
            path: Vault-relative path.

        Returns:
            Backend raw note read response.

        Raises:
            ValueError: If neither note_id nor path is provided.
        """
        if path is None and note_id is None:
            raise ValueError("note_id or path is required")
        params: JSONObject = {}
        if path is not None:
            params["path"] = path
        if note_id is not None:
            params["note_id"] = note_id
        return await client.get("/obsidian/notes/raw", params=params)
