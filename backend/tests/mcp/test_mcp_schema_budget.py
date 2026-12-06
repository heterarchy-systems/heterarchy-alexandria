"""Regression tests for MCP schema compression, budgets, and note anchor patching."""

from __future__ import annotations

import json
from typing import Any

import anyio
import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.schema_optimizer import (
    COMPOSITE_TYPED_TOOLS,
    MCP_MAX_TOOL_COUNT,
    MCP_RESIDENT_SCHEMA_BUDGET,
    MCP_TOTAL_WIRE_SCHEMA_BUDGET,
)
from app.mcp_server.server_runtime import build_mcp_server
from app.platform.config.mcp_config import McpApiConfig
from app.shared.serialization.orjson_codec import dumps_json, loads_json


def _collect_metadata_issues(
    node: object,
    *,
    path: str = "$",
) -> list[str]:
    issues: list[str] = []
    if not isinstance(node, dict):
        return issues
    if "title" in node:
        issues.append(f"metadata title leaked at {path}")
    if "default" in node and node["default"] is None:
        issues.append(f"default: null leaked at {path}")
    props = node.get("properties")
    if isinstance(props, dict):
        for prop_name, prop_schema in props.items():
            issues.extend(
                _collect_metadata_issues(
                    prop_schema,
                    path=f"{path}.properties[{prop_name!r}]",
                )
            )
    for key in ("items", "additionalProperties", "not"):
        if key in node:
            issues.extend(_collect_metadata_issues(node[key], path=f"{path}.{key}"))
    for list_key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        items = node.get(list_key)
        if isinstance(items, list):
            for index, item in enumerate(items):
                issues.extend(
                    _collect_metadata_issues(item, path=f"{path}.{list_key}[{index}]")
                )
    defs = node.get("$defs")
    if isinstance(defs, dict):
        for def_name, def_schema in defs.items():
            issues.extend(
                _collect_metadata_issues(
                    def_schema,
                    path=f"{path}.$defs[{def_name!r}]",
                )
            )
    return issues


def test_mcp_tool_count_and_schema_budgets_stay_within_ratchet() -> None:
    """Registered MCP tools must stay within the consolidated count and byte budgets."""
    server = build_mcp_server()
    tools = anyio.run(server.list_tools)

    assert len(tools) == MCP_MAX_TOOL_COUNT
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

    assert resident_chars <= MCP_RESIDENT_SCHEMA_BUDGET, (
        f"resident MCP schema {resident_chars} exceeded {MCP_RESIDENT_SCHEMA_BUDGET}"
    )
    assert wire_chars <= MCP_TOTAL_WIRE_SCHEMA_BUDGET, (
        f"wire MCP schema {wire_chars} exceeded {MCP_TOTAL_WIRE_SCHEMA_BUDGET}"
    )


def test_mcp_schema_optimizer_strips_titles_null_defaults_and_compresses_nullables() -> (
    None
):
    """Optimized tool schemas must omit Pydantic noise while keeping property names."""
    server = build_mcp_server()
    tools = anyio.run(server.list_tools)
    by_name = {tool.name: tool for tool in tools}

    issues: list[str] = []
    for tool in tools:
        issues.extend(
            _collect_metadata_issues(tool.input_schema, path=f"{tool.name}.input")
        )
        if tool.output_schema is not None:
            issues.extend(
                _collect_metadata_issues(tool.output_schema, path=f"{tool.name}.output")
            )
        assert "Args:" not in (tool.description or "")
        assert "Returns:" not in (tool.description or "")
    assert not issues, "\n".join(issues)

    # Literal argument named `title` must remain intact under `properties`.
    assert "title" in by_name["alexandria_create_note"].input_schema["properties"]
    assert "title" in by_name["alexandria_update_note"].input_schema["properties"]

    # Scalar optional inputs should fold into JSON Schema `type: [T, "null"]`.
    read_props = by_name["alexandria_read_note"].input_schema["properties"]
    assert read_props["note_id"]["type"] == ["string", "null"]
    assert "anyOf" not in read_props["note_id"]

    # Composite tools retain rich typed output schemas; JSONValue tools use compact wrapper.
    for name in COMPOSITE_TYPED_TOOLS:
        out_schema = by_name[name].output_schema
        assert out_schema is not None
        assert out_schema.get("properties") != {"result": {}}


def test_mcp_update_note_anchor_patch_and_write_body_omission() -> None:
    """Anchor body patching uses PATCH /obsidian/notes/body-patch and omits body echo."""
    calls: list[httpx.Request] = []

    async def transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            content=dumps_json(
                {
                    "id": "note-1",
                    "path": "Alexandria/Contexts/Projects/One.md",
                    "content_hash": "b" * 64,
                    "body": "# Full body that should not echo over MCP",
                }
            ),
        )

    client = AlexandriaApiClient(
        McpApiConfig(base_url="http://backend:8000", timeout=12.0),
        transport=httpx.MockTransport(transport),
    )
    server = build_mcp_server(client=client)
    update_tool = server._tool_manager.get_tool("alexandria_update_note")
    create_tool = server._tool_manager.get_tool("alexandria_create_note")
    assert update_tool is not None
    assert create_tool is not None

    patch_result: Any = anyio.run(
        update_tool.run,
        {
            "path": "Alexandria/Contexts/Projects/One.md",
            "expected_content_hash": "a" * 64,
            "old_text": "before span",
            "new_text": "after span",
        },
        None,
        True,
    )
    create_result: Any = anyio.run(
        create_tool.run,
        {
            "title": "One",
            "body": "# Created",
            "alexandria_type": "context",
            "match_by": "path",
            "path": "Alexandria/Contexts/Projects/One.md",
        },
        None,
        True,
    )

    assert calls[0].method == "PATCH"
    assert calls[0].url.path == "/obsidian/notes/body-patch"
    assert loads_json(calls[0].content) == {
        "path": "Alexandria/Contexts/Projects/One.md",
        "expected_content_hash": "a" * 64,
        "replacements": [{"old_text": "before span", "new_text": "after span"}],
    }
    patch_payload = patch_result.structured_content["result"]
    assert "body" not in patch_payload
    assert patch_payload["body_omitted"] is True

    assert calls[1].method == "POST"
    assert calls[1].url.path == "/obsidian/notes/create"
    create_payload = create_result.structured_content["result"]
    assert "body" not in create_payload
    assert create_payload["body_omitted"] is True


def test_mcp_maintenance_queue_rejects_over_fifty_job_ids() -> None:
    """Polling more than 50 job_ids must fail closed without calling the backend."""
    calls: list[httpx.Request] = []

    async def transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("fail-closed validation must not call backend")

    client = AlexandriaApiClient(
        McpApiConfig(base_url="http://backend:8000", timeout=12.0),
        transport=httpx.MockTransport(transport),
    )
    server = build_mcp_server(client=client)
    tool = server._tool_manager.get_tool("alexandria_maintenance_queue")
    assert tool is not None

    with pytest.raises((ToolError, ValueError), match=r"1\.\.50"):
        anyio.run(
            tool.run,
            {
                "action": "jobs",
                "job_ids": [f"job-{index}" for index in range(51)],
            },
            None,
            True,
        )
    assert calls == []


def test_mcp_update_note_rejects_mixing_anchor_patch_and_full_note_fields() -> None:
    """Mixing old_text anchor patching with full-note fields must fail closed."""
    calls: list[httpx.Request] = []

    async def transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("fail-closed validation must not call backend")

    client = AlexandriaApiClient(
        McpApiConfig(base_url="http://backend:8000", timeout=12.0),
        transport=httpx.MockTransport(transport),
    )
    server = build_mcp_server(client=client)
    tool = server._tool_manager.get_tool("alexandria_update_note")
    assert tool is not None

    with pytest.raises(
        (ToolError, ValueError),
        match="Anchor body patch cannot be combined with full-note fields: title",
    ):
        anyio.run(
            tool.run,
            {
                "path": "Alexandria/Contexts/Projects/One.md",
                "expected_content_hash": "a" * 64,
                "old_text": "before span",
                "new_text": "after span",
                "title": "Conflicting Title",
            },
            None,
            True,
        )
    assert calls == []
