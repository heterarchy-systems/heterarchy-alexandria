"""ASGI mount helpers for the heterarchy-alexandria HTTP MCP endpoint."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

from mcp.server.context import ServerRequestContext
from mcp.server.subscriptions import ListenHandler
from mcp_types import INTERNAL_ERROR, ErrorData, SubscriptionsListenRequestParams
from starlette.types import ASGIApp, Receive, Scope, Send

from app.mcp_server.http_auth_gate import McpHttpAuthGate
from app.mcp_server.local_oauth.runtime import LocalMcpOAuthRuntime
from app.mcp_server.server_runtime import (
    build_mcp_server,
    mcp_transport_security,
)
from app.mcp_server.tools.mcp_backend_gateway import McpBackendGateway
from app.shared.schemas.http_schemas import ProtocolErrorResponse
from app.shared.utils.http_helpers.response_headers import json_response

MCP_HTTP_MOUNT_PATH = "/"
MCP_PUBLIC_PATH = "/mcp"


class McpHttpMount:
    """Restart-safe ASGI delegate for the mounted FastMCP HTTP app."""

    def __init__(self, auth_gate: McpHttpAuthGate) -> None:
        self._auth_gate = auth_gate
        self._app: ASGIApp | None = None

    def set_app(self, app: ASGIApp | None) -> None:
        """Set the currently running FastMCP ASGI app.

        Args:
            app: Mounted app for the current FastAPI lifespan, or None at shutdown.
        """
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Delegate an unmatched FastAPI request to the active MCP app."""
        if _is_public_mcp_request(scope):
            auth_result = await self._auth_gate.authorize(scope)
            if not auth_result.allowed:
                response = json_response(
                    ProtocolErrorResponse(detail=auth_result.detail).model_dump_json(),
                    status_code=auth_result.status_code,
                    headers=dict(auth_result.headers),
                )
                await response(scope, receive, send)
                return
        if self._app is None:
            response = json_response(
                ProtocolErrorResponse(
                    detail="MCP server is not running"
                ).model_dump_json(),
                503,
                headers=None,
            )
            await response(scope, receive, send)
            return
        await self._app(scope, receive, send)


@asynccontextmanager
async def mcp_streamable_http_lifespan(
    gateway: McpBackendGateway,
    local_oauth_runtime: LocalMcpOAuthRuntime | None,
    transport_host: str,
) -> AsyncGenerator[tuple[ASGIApp, Callable[[], None]]]:
    """Run one restart-safe FastMCP Streamable HTTP app lifespan."""
    server = build_mcp_server(
        gateway=gateway,
        local_oauth_runtime=local_oauth_runtime,
    )
    mcp_app = server.streamable_http_app(
        streamable_http_path=MCP_PUBLIC_PATH,
        json_response=True,
        transport_security=mcp_transport_security(transport_host),
        host=transport_host,
    )
    manager = server.session_manager
    entry = manager.app.get_request_handler("subscriptions/listen")

    def close_subscriptions() -> None:
        # An already accepted request can finish reading its body after SIGTERM.
        if entry is not None and isinstance(entry.handler, ListenHandler):
            manager.app.add_request_handler(
                method="subscriptions/listen",
                params_type=SubscriptionsListenRequestParams,
                handler=_decline_subscription,
            )
            entry.handler.close()

    async with manager.run():
        yield mcp_app, close_subscriptions


async def _decline_subscription(
    _ctx: ServerRequestContext, _params: SubscriptionsListenRequestParams
) -> ErrorData:
    """Prevent a late subscription from reopening the drain."""
    return ErrorData(code=INTERNAL_ERROR, message="Server is shutting down")


def _is_public_mcp_request(scope: Scope) -> bool:
    if scope["type"] != "http":
        return False
    path = str(scope.get("path", ""))
    return path == MCP_PUBLIC_PATH or path.startswith(f"{MCP_PUBLIC_PATH}/")
