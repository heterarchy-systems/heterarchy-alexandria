"""Shared API client construction and command runner for Alexandria CLI commands."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import aclosing
from typing import TYPE_CHECKING

from app.cli.output import run_json_command
from app.shared.types.extra_types import JSONValue

if TYPE_CHECKING:
    from app.mcp_server.backend_api_client import AlexandriaApiClient


def build_api_client() -> AlexandriaApiClient:
    """Build a backend API client from environment-backed configuration."""
    from app.mcp_server.backend_api_client import AlexandriaApiClient
    from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig

    return AlexandriaApiClient(McpApiConfig.from_env())


def run_api_command(
    operation: Callable[[AlexandriaApiClient], Awaitable[JSONValue]],
    attention_required: Callable[[JSONValue], bool] | None = None,
) -> int:
    """Execute an async backend API operation and render its JSON result."""

    async def run_with_client() -> JSONValue:
        async with aclosing(build_api_client()) as client:
            return await operation(client)

    return run_json_command(
        run_with_client,
        error_prefix="Alexandria API error",
        attention_required=attention_required,
    )
