"""Regression tests for Core-5 MCP schema compression and byte budgets."""

from __future__ import annotations

import json

import anyio

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.server_runtime import build_mcp_server
from app.mcp_server.tools.mcp_backend_gateway import HttpMcpBackendGateway
from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig

_RESIDENT_SCHEMA_BUDGET = 10_850
_TOTAL_WIRE_SCHEMA_BUDGET = 26_700


def _schema_server():
    client = AlexandriaApiClient(McpApiConfig(base_url="http://localhost", timeout=5.0))
    return build_mcp_server(
        gateway=HttpMcpBackendGateway(client), local_oauth_runtime=None
    )


def test_mcp_tool_count_and_schema_budgets_stay_within_ratchet() -> None:
    """Registered Core-5 MCP tools must stay within the count and byte budgets."""
    server = _schema_server()
    tools = anyio.run(server.list_tools)

    assert len(tools) == 5
    resident_chars = sum(
        len(tool.name)
        + len(tool.description or "")
        + len(json.dumps(tool.input_schema, separators=(",", ":")))
        for tool in tools
    )
    wire_chars = len(
        json.dumps(
            [
                tool.model_dump(mode="json", by_alias=True, exclude_none=True)
                for tool in tools
            ],
            separators=(",", ":"),
        )
    )

    assert resident_chars <= _RESIDENT_SCHEMA_BUDGET, (
        f"resident MCP schema {resident_chars} exceeded {_RESIDENT_SCHEMA_BUDGET}"
    )
    assert wire_chars <= _TOTAL_WIRE_SCHEMA_BUDGET, (
        f"wire MCP schema {wire_chars} exceeded {_TOTAL_WIRE_SCHEMA_BUDGET}"
    )
