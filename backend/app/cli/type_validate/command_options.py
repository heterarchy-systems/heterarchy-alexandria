"""Typed CLI option contracts for heterarchy-alexandria commands."""

from __future__ import annotations

from typing import Annotated

import typer

from app.cli.type_validate.command_option_enums import RequiredMcpTool
from app.mcp_server.type_validate.mcp_transport_enums import McpTransport

DEFAULT_REQUIRED_MCP_TOOLS = tuple(tool.value for tool in RequiredMcpTool)

TransportOption = Annotated[
    McpTransport,
    typer.Option(
        "--transport",
        case_sensitive=True,
        help="MCP transport protocol.",
    ),
]
McpUrlOption = Annotated[
    str | None,
    typer.Option(
        "--mcp-url",
        help="MCP endpoint URL. Defaults to ALEXANDRIA_API_URL + /mcp/.",
    ),
]
RequiredToolOption = Annotated[
    list[str] | None,
    typer.Option(
        "--required-tool",
        help="Required tool name. Defaults to the Core 5 MCP tools.",
    ),
]
RequiredInputOption = Annotated[
    list[str] | None,
    typer.Option(
        "--required-input",
        help="Required advertised input path, e.g. TOOL.FIELD or TOOL.FIELD.NESTED_FIELD.",
    ),
]
ProjectOption = Annotated[
    str | None,
    typer.Option(
        "--project", help="Optional project filter, e.g. heterarchy-alexandria."
    ),
]
MaxCompactAgeDaysOption = Annotated[
    int,
    typer.Option(
        "--max-compact-age-days",
        help="Maximum acceptable age for the CURRENT Memory Compact.",
    ),
]
CoveredToOption = Annotated[
    str | None,
    typer.Option(
        "--covered-to",
        help="Optional coverage end timestamp for deterministic refreshes.",
    ),
]
ApplyOption = Annotated[
    bool,
    typer.Option(
        "--apply", help="Create the CURRENT compact when refresh is required."
    ),
]
ForceOption = Annotated[
    bool,
    typer.Option(
        "--force",
        help="Create a compact even when readiness is already fresh.",
    ),
]
