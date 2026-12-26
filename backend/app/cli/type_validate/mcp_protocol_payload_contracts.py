"""Pydantic contracts for MCP protocol payloads consumed by CLI checks."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated

from pydantic import ConfigDict, Field

from app.shared.schemas.common_schemas import StrictSchemaModel
from app.shared.serialization.orjson_codec import loads_json
from app.shared.type_validation.payload_list_filters import (
    OBJECT_LIST_ITEMS,
)
from app.shared.type_validation.strict_json_value import model_validate_json_value
from app.shared.types.extra_types import JSONObject, JSONValue

_UNSUPPORTED_INPUT_SCHEMA_KEYWORDS = frozenset(
    {
        "allOf",
        "anyOf",
        "oneOf",
        "not",
        "if",
        "then",
        "else",
        "patternProperties",
        "dependentSchemas",
    }
)
_JSON_SCHEMA_TYPES = frozenset(
    {"array", "boolean", "integer", "null", "number", "object", "string"}
)


class McpProtocolPayloadSchema(StrictSchemaModel):
    """Base schema for partial MCP protocol response validation."""

    model_config = ConfigDict(
        extra="ignore",
        frozen=True,
        use_enum_values=True,
        validate_default=True,
    )


class McpToolPayload(McpProtocolPayloadSchema):
    """Validated subset of an MCP tool descriptor."""

    name: str | None = None
    input_schema: JSONValue | None = Field(default=None, alias="inputSchema")


class McpToolsResultPayload(McpProtocolPayloadSchema):
    """Validated subset of an MCP tools/list result."""

    tools: Annotated[
        tuple[McpToolPayload, ...],
        Field(description="Tools for this MCP tools result payload."),
        OBJECT_LIST_ITEMS,
    ] = ()


class McpToolsListResponsePayload(McpProtocolPayloadSchema):
    """Validated subset of an MCP tools/list JSON-RPC response."""

    result: Annotated[
        McpToolsResultPayload,
        Field(description="Result for this MCP tools list response payload."),
    ] = McpToolsResultPayload()


class McpSmokeStatusPayload(McpProtocolPayloadSchema):
    """Validated subset of the CLI MCP smoke result payload."""

    ok: bool = False


def decode_mcp_json_response(text: str) -> JSONValue:
    """Decode JSON or SSE-framed JSON from an MCP HTTP response."""
    stripped = text.strip()
    if stripped.startswith("event:") or "\ndata:" in stripped:
        data_lines = [
            line.removeprefix("data:").strip()
            for line in stripped.splitlines()
            if line.startswith("data:")
        ]
        stripped = "\n".join(data_lines)
    return loads_json(stripped)


def mcp_tool_schemas(payload: JSONValue) -> dict[str, JSONValue]:
    """Index validated tools/list descriptors by their advertised tool name."""
    response = model_validate_json_value(
        McpToolsListResponsePayload, _object_or_empty(payload)
    )
    return {
        tool.name: tool.input_schema
        for tool in response.result.tools
        if tool.name is not None
    }


def mcp_input_schema_path_status(
    schema: JSONValue,
    field_path: Sequence[str],
) -> bool | None:
    """Return whether an advertised input-schema path exists, or None if unknown."""
    if not field_path or not isinstance(schema, dict):
        return None

    root = schema
    current: JSONValue = schema
    for field in field_path:
        current = _resolve_input_schema_ref(current, root)
        if not isinstance(current, dict):
            return None
        if any(keyword in current for keyword in _UNSUPPORTED_INPUT_SCHEMA_KEYWORDS):
            return None
        if "type" in current and current["type"] != "object":
            return None
        properties = current.get("properties")
        if properties is None:
            return False if current.get("type") == "object" else None
        if not isinstance(properties, dict):
            return None
        if field not in properties:
            return False
        current = properties[field]

    current = _resolve_input_schema_ref(current, root)
    if current is True:
        return True
    if not isinstance(current, dict):
        return None
    schema_type = current.get("type")
    if schema_type is None:
        return True if "type" not in current else None
    types = schema_type if isinstance(schema_type, list) else [schema_type]
    if not types or any(
        not isinstance(item, str) or item not in _JSON_SCHEMA_TYPES for item in types
    ):
        return None
    return True


def _resolve_input_schema_ref(schema: JSONValue, root: JSONObject) -> JSONValue | None:
    seen_refs: set[str] = set()
    while isinstance(schema, dict) and "$ref" in schema:
        if any(
            key not in {"$ref", "title", "description", "default", "examples"}
            for key in schema
        ):
            return None
        reference = schema["$ref"]
        if not isinstance(reference, str) or reference in seen_refs:
            return None
        seen_refs.add(reference)
        if not reference.startswith("#/"):
            return None
        schema = root
        for token in reference[2:].split("/"):
            if not isinstance(schema, dict):
                return None
            schema = schema.get(token.replace("~1", "/").replace("~0", "~"))
    return schema


def mcp_smoke_ok(payload: JSONValue) -> bool:
    """Return whether an MCP smoke result payload is healthy.

    Returns:
        True when all required MCP tools are exposed.
    """
    return (
        model_validate_json_value(McpSmokeStatusPayload, _object_or_empty(payload)).ok
        is True
    )


def _object_or_empty(payload: JSONValue) -> JSONObject:
    if isinstance(payload, dict):
        return payload
    return {}


class McpSmokeToolsResultPayload(McpProtocolPayloadSchema):
    """Output schema for CLI MCP tools/list smoke results."""

    ok: bool
    mcp_url: str
    required_tools: Annotated[
        tuple[str, ...],
        Field(description="Required tools for this MCP smoke tools result payload."),
    ] = ()
    missing_tools: Annotated[
        tuple[str, ...],
        Field(description="Missing tools for this MCP smoke tools result payload."),
    ] = ()
    tool_count: int
    required_inputs: Annotated[
        tuple[str, ...] | None,
        Field(description="Required advertised tool input paths for this smoke check."),
    ] = None
    missing_inputs: Annotated[
        tuple[str, ...] | None,
        Field(description="Required input paths absent from advertised schemas."),
    ] = None
    invalid_inputs: Annotated[
        tuple[str, ...] | None,
        Field(description="Required input paths with unknown or invalid schemas."),
    ] = None
