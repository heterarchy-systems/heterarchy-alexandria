"""Live Streamable HTTP MCP tool exposure check used by ``mcp smoke-tools``."""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from app.cli.type_validate.mcp_protocol_payload_contracts import (
    McpSmokeToolsResultPayload,
    decode_mcp_json_response,
    mcp_tool_names,
)
from app.mcp_server.backend_api_client import AlexandriaApiError
from app.platform.config.mcp_config import McpApiConfig
from app.shared.types.extra_types import JSONValue


class McpToolSmokeChecker:
    """Check live Streamable HTTP MCP tool exposure for required tools."""

    def __init__(
        self,
        settings: McpApiConfig,
        mcp_url: str | None,
        required_tools: Sequence[str],
    ) -> None:
        """Initialize McpToolSmokeChecker state and dependencies."""
        self._settings = settings
        self._endpoint = mcp_url or f"{settings.base_url.rstrip('/')}/mcp"
        self._required_tools = tuple(required_tools)

    async def run(self) -> JSONValue:
        """Return smoke-check status for the configured MCP endpoint.

        Returns:
            JSON-compatible smoke-check payload.
        """
        headers = self._headers()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self._settings.timeout)
            ) as client:
                init_response = await client.post(
                    self._endpoint,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {
                                "name": "heterarchy-alexandria-cli-smoke",
                                "version": "0.1.0",
                            },
                        },
                    },
                )
                init_response.raise_for_status()
                list_headers = self._session_headers(
                    headers,
                    init_response.headers.get("mcp-session-id"),
                )
                tools_response = await client.post(
                    self._endpoint,
                    headers=list_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/list",
                        "params": {},
                    },
                )
                tools_response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            message = exc.response.text
            raise AlexandriaApiError(exc.response.status_code, message) from exc
        except httpx.RequestError as exc:
            raise AlexandriaApiError(0, str(exc)) from exc

        tool_names = mcp_tool_names(decode_mcp_json_response(tools_response.text))
        missing = [tool for tool in self._required_tools if tool not in tool_names]
        result = McpSmokeToolsResultPayload(
            ok=not missing,
            mcp_url=self._endpoint,
            required_tools=self._required_tools,
            missing_tools=tuple(missing),
            tool_count=len(tool_names),
        )
        return result.model_dump(mode="json")

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        return headers

    def _session_headers(
        self,
        headers: dict[str, str],
        session_id: str | None,
    ) -> dict[str, str]:
        """Execute session headers.

        Args:
            session_id: Identifier for session.
        """
        list_headers = dict(headers)
        if session_id:
            list_headers["mcp-session-id"] = session_id
        return list_headers
