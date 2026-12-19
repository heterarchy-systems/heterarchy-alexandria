"""Shared API client construction and command runner for Alexandria CLI commands."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from app.cli.output import run_json_command
from app.shared.types.extra_types import JSONValue

if TYPE_CHECKING:
    from app.mcp_server.backend_api_client import AlexandriaApiClient


def build_api_client() -> AlexandriaApiClient:
    """Build a backend API client from environment-backed configuration.

    Returns:
        Configured Alexandria backend HTTP client.
    """
    from app.mcp_server.backend_api_client import AlexandriaApiClient
    from app.platform.config.mcp_config import McpApiConfig

    return AlexandriaApiClient(McpApiConfig.from_env())


def run_api_command(
    operation: Callable[[AlexandriaApiClient], Awaitable[JSONValue]],
) -> int:
    """Execute an async backend API operation and render its JSON result.

    Args:
        operation: Async callable receiving the configured backend API client.

    Returns:
        Process-style exit code.
    """
    return run_json_command(
        lambda: operation(build_api_client()),
        error_prefix="Alexandria API error",
    )
