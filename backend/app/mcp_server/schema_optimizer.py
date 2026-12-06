"""Resident MCP schema compression and budget enforcement (`osk-system` pattern).

Strips redundant Pydantic ``title`` annotations, ``default: null`` noise,
auto-generated boilerplate field descriptions, and verbose ``Args:`` docstring
duplications while compressing scalar nullable ``anyOf`` branches into standard
JSON Schema ``type: ["<T>", "null"]`` arrays.
"""

from __future__ import annotations

import re
from typing import Any, Final

from mcp.server import MCPServer

MCP_MAX_TOOL_COUNT: Final[int] = 26
MCP_RESIDENT_SCHEMA_BUDGET: Final[int] = 28_000
MCP_TOTAL_WIRE_SCHEMA_BUDGET: Final[int] = 52_000

COMPOSITE_TYPED_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "alexandria_recall",
        "alexandria_verified_upsert",
        "alexandria_verify",
        "alexandria_relate",
        "alexandria_execute_managed_spec",
    }
)

_BOILERPLATE_DESCRIPTION_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Z][^.]* for this [A-Za-z0-9 _-]+\.$"
)
_DOCSTRING_SECTION_SPLIT_RE: Final[re.Pattern[str]] = re.compile(
    r"\n\s*(?:Args|Returns|Raises|Yields):\s*\n"
)
_BLOCKED_NULLABLE_KEYS: Final[frozenset[str]] = frozenset(
    {"enum", "const", "$ref", "anyOf", "oneOf", "allOf", "not"}
)
_COMPACT_UNTYPED_OUTPUT_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "properties": {"result": {}},
    "required": ["result"],
}


def trim_tool_description(description: str | None) -> str:
    """Strip duplicate Google-docstring ``Args:``/``Returns:`` blocks from MCP wire text.

    Args:
        description: Raw Python docstring extracted by FastMCP.

    Returns:
        Concise summary and behavioral guidance paragraph(s).
    """
    if not description:
        return ""
    head = _DOCSTRING_SECTION_SPLIT_RE.split(description, maxsplit=1)[0]
    lines = [line.strip() for line in head.strip().splitlines()]
    return " ".join(line for line in lines if line)


def prune_json_schema(
    node: object,
    *,
    is_output: bool = False,
) -> object:
    """Recursively prune ``title``/``default: null`` noise and compress nullable ``anyOf``.

    Property names under ``properties`` (such as an input argument literally named
    ``title``) are preserved intact; only schema-metadata ``title`` keys are removed.

    Args:
        node: Raw Pydantic-generated JSON Schema node.
        is_output: Strip prose ``description`` keys when optimizing output schemas.

    Returns:
        Semantically equivalent compressed JSON Schema node.
    """
    if not isinstance(node, dict):
        return node
    cleaned: dict[str, Any] = {}  # type-contract: allow-any
    for key, value in node.items():
        if key == "title":
            continue
        if key == "default" and value is None:
            continue
        if (
            key == "description"
            and isinstance(value, str)
            and (is_output or _BOILERPLATE_DESCRIPTION_RE.match(value))
        ):
            continue
        cleaned[key] = value

    props = cleaned.get("properties")
    if isinstance(props, dict):
        cleaned["properties"] = {
            prop_name: prune_json_schema(prop_schema, is_output=is_output)
            for prop_name, prop_schema in props.items()
        }
    for sub_key in ("items", "additionalProperties", "not"):
        if sub_key in cleaned:
            cleaned[sub_key] = prune_json_schema(cleaned[sub_key], is_output=is_output)
    for list_key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        sub_list = cleaned.get(list_key)
        if isinstance(sub_list, list):
            cleaned[list_key] = [
                prune_json_schema(item, is_output=is_output) for item in sub_list
            ]
    defs = cleaned.get("$defs")
    if isinstance(defs, dict):
        cleaned["$defs"] = {
            def_name: prune_json_schema(def_schema, is_output=is_output)
            for def_name, def_schema in defs.items()
        }
    return _compress_nullable(cleaned)


def _compress_nullable(
    schema: dict[str, Any],  # type-contract: allow-any
) -> dict[str, Any]:  # type-contract: allow-any
    """Fold ``anyOf: [{type: T, ...}, {type: 'null'}]`` into ``type: [T, 'null']``.

    Args:
        schema: Pruned JSON Schema mapping.

    Returns:
        Nullable-compressed JSON Schema mapping.
    """
    branches = schema.get("anyOf")
    if not isinstance(branches, list) or len(branches) < 2:
        return schema
    outer_extra = {key: value for key, value in schema.items() if key != "anyOf"}
    if outer_extra.keys() & (_BLOCKED_NULLABLE_KEYS | {"type"}):
        return schema
    if all(
        isinstance(branch, dict)
        and set(branch) == {"type"}
        and isinstance(branch["type"], str)
        for branch in branches
    ):
        return {**outer_extra, "type": [branch["type"] for branch in branches]}
    if len(branches) == 2 and {"type": "null"} in branches:
        other = next((item for item in branches if item != {"type": "null"}), None)
        if (
            isinstance(other, dict)
            and isinstance(other.get("type"), str)
            and not (set(other) & _BLOCKED_NULLABLE_KEYS)
        ):
            merged = {**outer_extra, **other}
            merged["type"] = [other["type"], "null"]
            return merged
    return schema


def optimize_mcp_server_schemas(server: MCPServer) -> None:
    """Optimize every registered tool's description, inputSchema, and outputSchema in place.

    Args:
        server: Assembled MCPServer instance prior to serving or catalog hashing.
    """
    for tool in server._tool_manager.list_tools():
        tool.description = trim_tool_description(tool.description)
        pruned_params = prune_json_schema(tool.parameters)
        if isinstance(pruned_params, dict):
            tool.parameters = pruned_params
        if tool.name in COMPOSITE_TYPED_TOOLS and tool.output_schema is not None:
            pruned_out = prune_json_schema(tool.output_schema, is_output=True)
            if isinstance(pruned_out, dict):
                tool.output_schema = pruned_out
        elif tool.output_schema is not None:
            tool.output_schema = dict(_COMPACT_UNTYPED_OUTPUT_SCHEMA)
