"""MCP server tests for the Core-5 HTTP-only Alexandria MCP surface."""

from __future__ import annotations


import anyio
import httpx
from fastapi.testclient import TestClient
from mcp.shared.inbound import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY
from tests.config_test_data import application_container
from tests.mcp.client_helpers import make_mcp_client as _client

from app.main import app as default_app, create_app
from app.mcp_server.http_mount import mcp_streamable_http_lifespan
from app.mcp_server.server_runtime import (
    DEFAULT_MCP_TRANSPORT_HOST,
    build_mcp_server,
)
from app.mcp_server.tools.mcp_backend_gateway import HttpMcpBackendGateway
from app.mcp_server.tools.obsidian.obsidian_backend_gateway import (
    ObsidianNoteReadGateway,
)
from app.shared.serialization.orjson_codec import loads_json


def test_fastapi_app_accepts_tunnel_host_for_streamable_http_mcp() -> None:
    """FastAPI should expose MCP to reverse-tunnel hosts without 421."""
    app = create_app(application_container(mcp_auth_mode="none"))
    initialize_request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1.0"},
        },
    }

    try:
        with TestClient(
            app, base_url="https://b973-121-135-181-35.ngrok-free.app"
        ) as client:
            response = client.post(
                "/mcp/",
                json=initialize_request,
                headers={"Accept": "application/json, text/event-stream"},
            )
    finally:
        default_app.state.container.wire()

    assert response.status_code == 200
    assert response.json()["result"]["serverInfo"]["name"] == "heterarchy-alexandria"


def test_shutdown_finishes_mcp_listens_and_prevents_late_subscriptions() -> None:
    """A long-lived HTTP POST must finish before ASGI shutdown can start."""

    async def scenario() -> None:
        backend, _ = _client()
        async with mcp_streamable_http_lifespan(
            gateway=HttpMcpBackendGateway(backend),
            local_oauth_runtime=None,
            transport_host=DEFAULT_MCP_TRANSPORT_HOST,
        ) as (app, drain):

            async def transport(scope, receive, send):
                async def on_frame(message):
                    await send(message)
                    if b"notifications/subscriptions/acknowledged" in message.get(
                        "body", b""
                    ):
                        drain()

                await app(scope, receive, on_frame)

            version = "2026-07-28"
            method = "subscriptions/listen"
            headers = {
                "accept": "application/json, text/event-stream",
                "mcp-method": method,
                "mcp-protocol-version": version,
            }
            params = {
                "_meta": {
                    PROTOCOL_VERSION_META_KEY: version,
                    CLIENT_CAPABILITIES_META_KEY: {},
                },
                "notifications": {"toolsListChanged": True},
            }
            request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=transport),
                base_url="http://localhost",
                headers=headers,
            ) as client:
                with anyio.fail_after(5):
                    first = await client.post("/mcp", json=request)
                    late = await client.post("/mcp", json=request)
            assert first.status_code == 200
            frames = [
                loads_json(line[6:])
                for line in first.text.splitlines()
                if line.startswith("data: ")
            ]
            assert frames[0]["method"] == "notifications/subscriptions/acknowledged"
            assert "result" in frames[-1]
            assert "error" in late.json()

    anyio.run(scenario)


def test_fastmcp_server_registers_required_alexandria_tools() -> None:
    """MCP exposes only the exact Core-5 tools and excludes all retired tools."""
    client, _ = _client()
    server = build_mcp_server(
        gateway=HttpMcpBackendGateway(client), local_oauth_runtime=None
    )

    tools = anyio.run(server.list_tools)
    names = {tool.name for tool in tools}

    assert len(tools) == 5
    composite_names = {
        "alexandria_recall",
        "alexandria_verified_upsert",
        "alexandria_relate",
    }
    for tool in tools:
        if tool.name in composite_names:
            assert tool.output_schema is not None
    assert names == {
        "alexandria_context_brief",
        "alexandria_recall",
        "alexandria_read_note",
        "alexandria_verified_upsert",
        "alexandria_relate",
    }
    instructions = server.instructions or ""
    assert "heterarchy-alexandria" in instructions
    for tool_name in names:
        assert tool_name in instructions


def test_mcp_path_parameters_are_percent_encoded() -> None:
    """MCP path arguments should remain a single backend path segment."""
    client, calls = _client()

    async def run_tools() -> None:
        await ObsidianNoteReadGateway.read_note(
            client, note_id="note/1?raw=true#anchor", path=None
        )

    anyio.run(run_tools)

    paths = [str(request.url).removeprefix("http://backend:8000") for request in calls]
    assert paths == ["/obsidian/notes/note%2F1%3Fraw%3Dtrue%23anchor"]
