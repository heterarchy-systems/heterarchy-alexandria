"""Keep backend failures readable for MCP clients."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ToolError

from app.mcp_server.backend_api_client import AlexandriaApiError


@contextmanager
def backend_errors_for_client() -> Generator[None]:
    """Re-raise backend API errors as tool errors.

    The MCP SDK reports any other exception as a bare ``Error executing tool``,
    which would hide the HTTP status and message agents act on (409 CAS
    conflicts, 404 misses).
    """
    try:
        yield
    except AlexandriaApiError as exc:
        raise ToolError(str(exc)) from exc
