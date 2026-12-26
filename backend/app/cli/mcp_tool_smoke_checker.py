"""Live Streamable HTTP MCP tool exposure check used by ``mcp smoke-tools``."""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from app.cli.type_validate.mcp_protocol_payload_contracts import (
    McpSmokeToolsResultPayload,
    decode_mcp_json_response,
    mcp_input_schema_path_status,
    mcp_tool_schemas,
)
from app.mcp_server.backend_api_client import AlexandriaApiError
from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig
from app.shared.types.extra_types import JSONValue


class McpToolSmokeChecker:
    """Check live Streamable HTTP MCP tool exposure for required tools."""

    def __init__(
        self,
        settings: McpApiConfig,
        mcp_url: str | None,
        required_tools: Sequence[str],
        required_inputs: Sequence[str] = (),
    ) -> None:
        self._settings = settings
        endpoint = mcp_url or f"{settings.base_url.rstrip('/')}/mcp"
        # Older setup examples used /mcp/ which redirects on POST.
        self._endpoint = endpoint[:-1] if endpoint.endswith("/mcp/") else endpoint
        self._required_tools = tuple(required_tools)
        self._required_inputs = tuple(required_inputs)

    async def run(self) -> JSONValue:
        """Return smoke-check status for the configured MCP endpoint."""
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

        schemas = mcp_tool_schemas(decode_mcp_json_response(tools_response.text))
        missing = [name for name in self._required_tools if name not in schemas]
        missing_inputs: list[str] = []
        invalid_inputs: list[str] = []
        for required_input in self._required_inputs:
            parts = required_input.split(".")
            if len(parts) < 2 or any(not part for part in parts):
                invalid_inputs.append(required_input)
                continue
            tool_name, *field_path = parts
            if tool_name not in schemas:
                missing_inputs.append(required_input)
                continue
            path_status = mcp_input_schema_path_status(
                schema=schemas[tool_name], field_path=field_path
            )
            if path_status is False:
                missing_inputs.append(required_input)
            elif path_status is None:
                invalid_inputs.append(required_input)

        result = McpSmokeToolsResultPayload(
            ok=not missing and not missing_inputs and not invalid_inputs,
            mcp_url=self._endpoint,
            required_tools=self._required_tools,
            missing_tools=tuple(missing),
            tool_count=len(schemas),
            required_inputs=self._required_inputs or None,
            missing_inputs=tuple(missing_inputs) if self._required_inputs else None,
            invalid_inputs=tuple(invalid_inputs) if self._required_inputs else None,
        )
        return result.model_dump(mode="json", exclude_none=True)

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }

    def _session_headers(
        self,
        headers: dict[str, str],
        session_id: str | None,
    ) -> dict[str, str]:
        list_headers = dict(headers)
        if session_id:
            list_headers["mcp-session-id"] = session_id
        return list_headers
