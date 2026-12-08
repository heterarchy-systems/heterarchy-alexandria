"""Shared API client and gateway construction for Alexandria CLI commands."""

from __future__ import annotations

from app.cli.gateways.compact_http_gateway import CompactHttpGateway
from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.platform.config.mcp_config import McpApiConfig


def build_api_client() -> AlexandriaApiClient:
    """Build a backend API client from environment-backed configuration.

    Returns:
        Configured Alexandria backend HTTP client.
    """
    return AlexandriaApiClient(McpApiConfig.from_env())


def build_compact_gateway() -> CompactHttpGateway:
    """Build a compact/steward HTTP gateway from environment-backed API settings.

    Returns:
        Compact HTTP gateway bound to the configured Alexandria backend.
    """
    return CompactHttpGateway(build_api_client())
