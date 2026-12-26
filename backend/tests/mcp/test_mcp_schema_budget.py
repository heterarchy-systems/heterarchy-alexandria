"""Regression tests for Core-5 MCP schema compression and byte budgets."""

from __future__ import annotations

import json

import anyio

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.schema_optimizer import COMPOSITE_TYPED_TOOLS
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


def test_mcp_schema_optimizer_strips_titles_null_defaults_and_compresses_nullables() -> (
    None
):
    """Optimized Core-5 tool schemas omit Pydantic noise while keeping property names."""
    server = _schema_server()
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

    # Literal property named `title` must remain intact under `properties`.
    upsert_defs = by_name["alexandria_verified_upsert"].input_schema["$defs"]
    assert "title" in upsert_defs["ObsidianVerifiedUpsertRequestSchema"]["properties"]

    # Scalar optional inputs should fold into JSON Schema `type: [T, "null"]`.
    read_props = by_name["alexandria_read_note"].input_schema["properties"]
    assert read_props["note_id"]["type"] == ["string", "null"]
    assert "anyOf" not in read_props["note_id"]

    # Composite tools retain rich typed output schemas; JSONValue tools use compact wrapper.
    assert COMPOSITE_TYPED_TOOLS == frozenset(
        {
            "alexandria_recall",
            "alexandria_verified_upsert",
            "alexandria_relate",
        }
    )
    for name in COMPOSITE_TYPED_TOOLS:
        out_schema = by_name[name].output_schema
        assert out_schema is not None
        assert out_schema.get("properties") != {"result": {}}
    for name in ("alexandria_context_brief", "alexandria_read_note"):
        out_schema = by_name[name].output_schema
        assert out_schema is not None
        assert out_schema.get("properties") == {"result": {}}
