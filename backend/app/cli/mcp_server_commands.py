"""Typer commands for Alexandria MCP server launch and smoke checks."""

from __future__ import annotations

import typer

from app.cli.output import run_json_command
from app.cli.type_validate.command_options import (
    DEFAULT_REQUIRED_MCP_TOOLS,
    McpUrlOption,
    RequiredInputOption,
    RequiredToolOption,
    TransportOption,
)
from app.mcp_server.type_validate.mcp_transport_enums import McpTransport
from app.shared.types.extra_types import JSONValue

mcp_app = typer.Typer(
    help="Run MCP server and live MCP checks.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
)


@mcp_app.command("serve")
def _serve(
    transport: TransportOption = McpTransport.STDIO,
) -> int:
    """Serve Alexandria MCP using the selected transport."""
    from app.mcp_server import server_runtime

    return server_runtime.main(["--transport", transport.value])


@mcp_app.command("smoke-tools")
def _smoke_tools_command(
    mcp_url: McpUrlOption = None,
    required_tool: RequiredToolOption = None,
    required_input: RequiredInputOption = None,
) -> int:
    """Check that required live MCP tools are exposed."""
    from app.cli.mcp_tool_smoke_checker import McpToolSmokeChecker
    from app.cli.type_validate.mcp_protocol_payload_contracts import mcp_smoke_ok
    from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig

    async def operation() -> JSONValue:
        checker = McpToolSmokeChecker(
            settings=McpApiConfig.from_env(),
            mcp_url=mcp_url,
            required_tools=required_tool or DEFAULT_REQUIRED_MCP_TOOLS,
            required_inputs=required_input or (),
        )
        return await checker.run()

    return run_json_command(
        operation,
        error_prefix="Alexandria MCP smoke error",
        attention_required=lambda payload: not mcp_smoke_ok(payload),
    )
