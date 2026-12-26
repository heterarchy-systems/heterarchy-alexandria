"""MCP server tests for the Core-5 HTTP-only Alexandria MCP surface."""

from __future__ import annotations

from collections.abc import Awaitable

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.shared.inbound import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY
from mcp_types import Tool
from tests.config_test_data import application_container
from tests.mcp.client_helpers import make_mcp_client as _client

from app.main import app as default_app, create_app
from app.mcp_server.http_mount import mcp_streamable_http_lifespan
from app.mcp_server.server_runtime import (
    DEFAULT_MCP_TRANSPORT_HOST,
    build_mcp_server,
    mcp_transport_security,
)
from app.mcp_server.tools.contexts.context_backend_gateway import (
    alexandria_context_brief,
)
from app.mcp_server.tools.mcp_backend_gateway import HttpMcpBackendGateway
from app.mcp_server.tools.obsidian.obsidian_backend_gateway import (
    ObsidianNoteReadGateway,
)
from app.mcp_server.toolset_revision import (
    TOOLSET_REVISION_META_KEY,
    compute_toolset_revision,
)
from app.memory.domain.event_enum.context_enums import RagStrategy
from app.memory.interface.schemas.context.context_brief_schema import (
    ContextBriefRequest,
)
from app.shared.serialization.orjson_codec import loads_json
from app.shared.types.extra_types import JSONValue


async def _await_json(awaitable: Awaitable[JSONValue]) -> JSONValue:
    result = await awaitable
    return result


def _run_json(awaitable: Awaitable[JSONValue]) -> JSONValue:
    result = anyio.run(_await_json, awaitable)
    return result


def test_mcp_client_sends_backend_http_without_custom_auth_headers() -> None:
    """MCP client should call the backend URL without custom auth headers."""
    client, calls = _client()

    payload = _run_json(
        alexandria_context_brief(
            client,
            ContextBriefRequest(
                query="context recall",
                limit=3,
                strategy=RagStrategy.FTS_ONLY,
                byte_budget=2048,
                record_budget=2,
            ),
        )
    )

    request = calls[0]
    request_body = loads_json(request.content or b"{}")
    assert payload == {"ok": True}
    assert request.method == "POST"
    assert str(request.url) == "http://backend:8000/memory/contexts/retrieval/brief"
    assert request.headers["accept"] == "application/json"
    assert request.headers["content-type"] == "application/json"
    assert "authorization" not in request.headers
    assert "x-alexandria-operator-key" not in request.headers
    assert request_body == {
        "query": "context recall",
        "strategy": "FTS_ONLY",
        "limit": 3,
        "byte_budget": 2048,
        "record_budget": 2,
        "include_daily_compacts": False,
    }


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


def test_mcp_read_note_gateway_supports_parsed_and_raw_modes() -> None:
    """Single-note read gateway maps id, path, and raw reads cleanly."""
    client, calls = _client()

    async def run_tools() -> None:
        await ObsidianNoteReadGateway.read_note(
            client, note_id=None, path="Alexandria/Contexts/Note.md"
        )
        await ObsidianNoteReadGateway.read_note(client, note_id="note-1", path=None)
        await ObsidianNoteReadGateway.read_note_raw(
            client, path="Alexandria/Contexts/Note.md", note_id=None
        )
        with pytest.raises(ValueError, match="note_id or path is required"):
            await ObsidianNoteReadGateway.read_note(client, note_id=None, path=None)
        with pytest.raises(ValueError, match="note_id or path is required"):
            await ObsidianNoteReadGateway.read_note_raw(client, note_id=None, path=None)

    anyio.run(run_tools)

    assert [
        (call.method, str(call.url).removeprefix("http://backend:8000"))
        for call in calls
    ] == [
        ("GET", "/obsidian/notes?path=Alexandria%2FContexts%2FNote.md"),
        ("GET", "/obsidian/notes/note-1"),
        ("GET", "/obsidian/notes?raw=true&path=Alexandria%2FContexts%2FNote.md"),
    ]


def test_api_client_reuses_one_connection_pool_within_a_loop() -> None:
    """CLI commands that call the backend repeatedly keep one connection pool."""
    client, _ = _client()

    async def exercise_pool() -> None:
        await client.get("/obsidian/notes", params={"path": "Alexandria/A.md"})
        pool = client._client
        await client.get("/obsidian/notes", params={"path": "Alexandria/B.md"})
        assert pool is not None
        assert client._client is pool

    anyio.run(exercise_pool)


def test_startup_prewarms_graph_projection_reader_without_crashing_on_failure() -> None:
    """Startup background task should pre-warm graph_projection_reader.state() safely."""
    from dependency_injector import providers

    from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
        ObsidianGraphProjectionState,
    )

    class _RecordingGraphReader:
        def __init__(self) -> None:
            self.state_calls = 0

        async def state(self) -> ObsidianGraphProjectionState:
            self.state_calls += 1
            return ObsidianGraphProjectionState(
                initialized=True,
                run_id="warmup-run",
                projection_version=1,
            )

    reader = _RecordingGraphReader()
    container = application_container(
        mcp_auth_mode="none",
        rag_vector_enabled=False,
        rag_embedding_recovery_on_startup=False,
    )
    app = create_app(container)
    try:
        with (
            container.graph_projection_reader.override(providers.Object(reader)),
            TestClient(app, base_url="http://localhost") as http_client,
        ):
            response = http_client.get("/")
            assert response.status_code == 200
    finally:
        default_app.state.container.wire()

    assert reader.state_calls == 1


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


def test_mcp_v2_transport_security_allows_tunnel_host() -> None:
    """Non-local binds should explicitly disable localhost-only protection."""
    tunnel_security = mcp_transport_security(DEFAULT_MCP_TRANSPORT_HOST)

    assert tunnel_security is not None
    assert tunnel_security.enable_dns_rebinding_protection is False
    assert mcp_transport_security("localhost") is None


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


def _revision_probe_tool(name: str, property_name: str) -> Tool:
    """Build one minimal discovery tool definition for revision assertions."""
    return Tool(
        name=name,
        input_schema={
            "type": "object",
            "properties": {property_name: {"type": "string"}},
            "required": [property_name],
        },
    )


def _observed_toolset_revision(tools: list[Tool]) -> str:
    """Return the single revision stamped across one tools/list response."""
    revisions = {
        tool.meta[TOOLSET_REVISION_META_KEY] if tool.meta else None for tool in tools
    }
    assert len(revisions) == 1
    revision = revisions.pop()
    assert isinstance(revision, str)
    return revision


def test_mcp_tools_list_carries_stable_toolset_revision() -> None:
    """Every tools/list entry carries one stable revision across calls."""
    client, _ = _client()
    server = build_mcp_server(
        gateway=HttpMcpBackendGateway(client), local_oauth_runtime=None
    )

    first = anyio.run(server.list_tools)
    second = anyio.run(server.list_tools)

    revision = _observed_toolset_revision(first)
    assert len(revision) == 16
    assert _observed_toolset_revision(second) == revision
    names = {tool.name for tool in first}
    assert {
        "alexandria_recall",
        "alexandria_verified_upsert",
    } <= names


def test_mcp_toolset_revision_changes_when_tool_schema_changes() -> None:
    """A same-named tool with a different input schema must move the revision."""
    client, _ = _client()
    first_server = build_mcp_server(
        gateway=HttpMcpBackendGateway(client), local_oauth_runtime=None
    )
    second_server = build_mcp_server(
        gateway=HttpMcpBackendGateway(client), local_oauth_runtime=None
    )

    @first_server.tool(name="alexandria_test_schema_probe")
    async def _schema_probe_compact(marker: str) -> JSONValue:
        return marker

    @second_server.tool(name="alexandria_test_schema_probe")
    async def _schema_probe_extended(marker: str, extra: int) -> JSONValue:
        return marker

    first_revision = _observed_toolset_revision(anyio.run(first_server.list_tools))
    second_revision = _observed_toolset_revision(anyio.run(second_server.list_tools))

    assert first_revision != second_revision


def test_mcp_toolset_revision_normalizes_schema_key_order() -> None:
    """Neither tool order nor schema key order moves the revision."""
    first = [
        _revision_probe_tool("alexandria_b_tool", "alpha"),
        _revision_probe_tool("alexandria_a_tool", "beta"),
    ]
    second = [
        _revision_probe_tool("alexandria_a_tool", "beta"),
        Tool(
            name="alexandria_b_tool",
            input_schema={
                "required": ["alpha"],
                "properties": {"alpha": {"type": "string"}},
                "type": "object",
            },
        ),
    ]

    assert compute_toolset_revision(second) == compute_toolset_revision(first)
