"""Typer commands for Alexandria MCP server launch and smoke checks."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

import typer

from app.cli.output import run_json_command
from app.cli.type_validate.command_options import (
    DEFAULT_REQUIRED_MCP_TOOLS,
    McpUrlOption,
    RequiredToolOption,
    TransportOption,
)
from app.mcp_server.type_validate.mcp_transport_enums import McpTransport
from app.shared.types.extra_types import JSONValue

if TYPE_CHECKING:
    from app.platform.config.mcp_config import McpApiConfig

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
    """Serve Alexandria MCP using the selected transport.

    Args:
        transport: Transport used by this operation.

    Returns:
        int result produced by serve.
    """
    from app.mcp_server import server_runtime

    return server_runtime.main(["--transport", transport.value])


@mcp_app.command("smoke-tools")
def _smoke_tools_command(
    mcp_url: McpUrlOption = None,
    required_tool: RequiredToolOption = None,
) -> int:
    """Check that required live MCP tools are exposed.

    Args:
        mcp_url: Mcp url used by this operation.
        required_tool: Required tool used by this operation.

    Returns:
        int result produced by smoke tools command.
    """
    from app.cli.type_validate.mcp_protocol_payload_contracts import mcp_smoke_ok
    from app.platform.config.mcp_config import McpApiConfig

    required_tools = required_tool or list(DEFAULT_REQUIRED_MCP_TOOLS)

    async def operation() -> JSONValue:
        return await _mcp_smoke_tools(
            settings=McpApiConfig.from_env(),
            mcp_url=mcp_url,
            required_tools=required_tools,
        )

    exit_code = run_json_command(
        operation,
        error_prefix="Alexandria MCP smoke error",
        attention_required=lambda payload: not mcp_smoke_ok(payload),
    )
    return exit_code


async def _mcp_smoke_tools(
    settings: McpApiConfig,
    mcp_url: str | None,
    required_tools: Sequence[str],
) -> JSONValue:
    from app.cli.mcp_tool_smoke_checker import McpToolSmokeChecker

    checker = McpToolSmokeChecker(
        settings=settings,
        mcp_url=mcp_url,
        required_tools=required_tools,
    )
    return await checker.run()
