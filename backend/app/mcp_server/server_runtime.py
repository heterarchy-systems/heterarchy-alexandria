"""heterarchy-alexandria MCP server bootstrap."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.local_oauth.approval import register_local_oauth_approval_route
from app.mcp_server.local_oauth.runtime import LocalMcpOAuthRuntime
from app.mcp_server.schema_optimizer import optimize_mcp_server_schemas
from app.mcp_server.tools.contexts.context_recall_registration import (
    register_context_brief_tool,
)
from app.mcp_server.tools.contexts.recall_registration import (
    register_high_level_recall_tool,
)
from app.mcp_server.tools.mcp_backend_gateway import (
    HttpMcpBackendGateway,
    McpBackendGateway,
)
from app.mcp_server.tools.obsidian.obsidian_note_registration import (
    register_obsidian_note_tools,
)
from app.mcp_server.tools.obsidian.obsidian_relation_registration import (
    register_obsidian_relation_tools,
)
from app.mcp_server.tools.obsidian.verified_upsert.verified_upsert_registration import (
    register_verified_upsert_tools,
)
from app.mcp_server.toolset_revision import ToolsetRevisionMCPServer
from app.mcp_server.type_validate.mcp_transport_enums import McpTransport
from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig

DEFAULT_MCP_TRANSPORT_HOST = "0.0.0.0"
DEFAULT_MCP_STREAMABLE_HTTP_PATH = "/mcp"
_LOCAL_TRANSPORT_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def build_mcp_server(
    client: AlexandriaApiClient | None = None,
    local_oauth_runtime: LocalMcpOAuthRuntime | None = None,
    gateway: McpBackendGateway | None = None,
) -> MCPServer:
    """Build the heterarchy-alexandria MCPServer server.

    Args:
        client: Optional backend API client for tests.
        local_oauth_runtime: Optional self-hosted OAuth provider and settings.
        gateway: Optional pre-configured MCP backend tool gateway.

    Returns:
        MCPServer server with async tool callbacks registered. Every tool's
        discovery ``_meta`` carries the observation-only tool-set revision
        under ``alexandria.toolset_revision``.
    """
    backend_gateway: McpBackendGateway = (
        HttpMcpBackendGateway(
            AlexandriaApiClient(McpApiConfig.from_env()) if client is None else client
        )
        if gateway is None
        else gateway
    )
    instructions = (
        "Core MCP tools: use alexandria_context_brief for budgeted context delivery, "
        "alexandria_recall for multi-scope memory retrieval, alexandria_read_note for "
        "exact parsed or raw note reads, alexandria_verified_upsert for duplicate-safe "
        "logical memory writes, and alexandria_relate for typed note relationships. "
        "Inspect source durability separately from projection state, preserve the same "
        "request and idempotency key on retry, and resolve unknown mutation outcomes "
        "by durable readback before retrying. For Memory Compact stewardship, raw note "
        "CRUD/anchor-patch/repair/move-plan, graph care, and operational "
        "readiness/RAG/recovery/DLQ workflows, use the heterarchy-alexandria CLI "
        "(compact, notes, graph, ops)."
    )
    if local_oauth_runtime is None:
        server = ToolsetRevisionMCPServer(
            "heterarchy-alexandria",
            instructions=instructions,
        )
    else:
        server = ToolsetRevisionMCPServer(
            "heterarchy-alexandria",
            instructions=instructions,
            auth_server_provider=local_oauth_runtime.provider,
            auth=local_oauth_runtime.auth_settings,
        )
        register_local_oauth_approval_route(
            server=server,
            approval_service=local_oauth_runtime.approval_service,
        )
    register_context_brief_tool(server, backend_gateway)
    register_high_level_recall_tool(server, backend_gateway)
    register_obsidian_note_tools(server, backend_gateway)
    register_verified_upsert_tools(server, backend_gateway)
    register_obsidian_relation_tools(server, backend_gateway)
    optimize_mcp_server_schemas(server)
    return server


def mcp_transport_security(
    transport_host: str,
) -> TransportSecuritySettings | None:
    """Return the explicit MCP v2 DNS-rebinding policy for one bind host.

    Localhost keeps the SDK's secure default allowlist. A non-local bind is used
    behind Alexandria's outer FastAPI/OAuth boundary and therefore explicitly
    disables the SDK's localhost-only Host allowlist instead of relying on the
    implicit non-local behavior.

    Args:
        transport_host: Host address used by the Streamable HTTP or SSE transport.

    Returns:
        Explicit non-local transport security policy, or None for SDK defaults.
    """
    if transport_host in _LOCAL_TRANSPORT_HOSTS:
        return None
    return TransportSecuritySettings(enable_dns_rebinding_protection=False)


def run_mcp_server(
    server: MCPServer,
    transport: McpTransport,
    transport_host: str = DEFAULT_MCP_TRANSPORT_HOST,
) -> None:
    """Run one MCP v2 server with transport-owned configuration.

    Args:
        server: Configured high-level MCP v2 server.
        transport: Selected transport protocol.
        transport_host: Bind host for network transports.
    """
    if transport is McpTransport.STDIO:
        server.run(transport="stdio")
        return
    security = mcp_transport_security(transport_host)
    if transport is McpTransport.SSE:
        server.run(
            transport="sse",
            host=transport_host,
            transport_security=security,
        )
        return
    server.run(
        transport="streamable-http",
        host=transport_host,
        streamable_http_path=DEFAULT_MCP_STREAMABLE_HTTP_PATH,
        json_response=True,
        transport_security=security,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the heterarchy-alexandria MCPServer server.

    Args:
        argv: Optional process arguments without the executable name.

    Returns:
        Process-style exit code after the MCP server exits normally.
    """
    parser = argparse.ArgumentParser(prog="heterarchy-alexandria mcp serve")
    parser.add_argument(
        "--transport",
        choices=[transport.value for transport in McpTransport],
        default=McpTransport.STDIO.value,
        help="MCP transport protocol.",
    )
    args = parser.parse_args(argv)
    server = build_mcp_server()
    run_mcp_server(
        server,
        McpTransport(args.transport),
        DEFAULT_MCP_TRANSPORT_HOST,
    )
    return 0
