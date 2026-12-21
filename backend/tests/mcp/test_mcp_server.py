"""MCP server tests for the Core-5 HTTP-only Alexandria MCP surface."""

from __future__ import annotations

from collections.abc import Awaitable
from inspect import iscoroutinefunction

import anyio
import pytest
from fastapi.testclient import TestClient
from mcp_types import Tool
from tests.config_test_data import application_container
from tests.mcp.client_helpers import make_mcp_client as _client

from app.main import app as default_app, create_app
from app.mcp_server.server_runtime import (
    DEFAULT_MCP_TRANSPORT_HOST,
    build_mcp_server,
    mcp_transport_security,
)
from app.mcp_server.tools.contexts.context_backend_gateway import (
    alexandria_context_brief,
)
from app.mcp_server.tools.contexts.recall_backend_gateway import alexandria_recall
from app.mcp_server.tools.obsidian.obsidian_backend_gateway import (
    ObsidianNoteReadGateway,
)
from app.mcp_server.tools.obsidian.obsidian_relation_backend_gateway import (
    alexandria_relate,
)
from app.mcp_server.tools.obsidian.verified_upsert.verified_upsert_backend_gateway import (
    alexandria_verified_upsert,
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

_ROUTER_PACKAGES = [
    "app.connections.interface.routers",
    "app.memory.interface.routers",
    "app.obsidian.interface.routers",
    "app.operations.interface.routers",
]


async def _await_json(awaitable: Awaitable[JSONValue]) -> JSONValue:
    result = await awaitable
    return result


def _run_json(awaitable: Awaitable[JSONValue]) -> JSONValue:
    result = anyio.run(_await_json, awaitable)
    return result


def test_mcp_backend_tool_gateway_are_async_http_boundaries() -> None:
    """Core-5 MCP HTTP gateways should remain async boundaries."""
    async_tools = [
        alexandria_context_brief,
        alexandria_recall,
        ObsidianNoteReadGateway.read_note,
        ObsidianNoteReadGateway.read_note_raw,
        alexandria_verified_upsert,
        alexandria_relate,
    ]

    assert all(iscoroutinefunction(tool) for tool in async_tools)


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
            client, note_id="note/1?raw=true#anchor"
        )

    anyio.run(run_tools)

    paths = [str(request.url).removeprefix("http://backend:8000") for request in calls]
    assert paths == ["/obsidian/notes/note%2F1%3Fraw%3Dtrue%23anchor"]


def test_mcp_read_note_gateway_supports_parsed_and_raw_modes() -> None:
    """Single-note read gateway maps id, path, and raw reads cleanly."""
    client, calls = _client()

    async def run_tools() -> None:
        await ObsidianNoteReadGateway.read_note(
            client, path="Alexandria/Contexts/Note.md"
        )
        await ObsidianNoteReadGateway.read_note(client, note_id="note-1")
        await ObsidianNoteReadGateway.read_note_raw(
            client, path="Alexandria/Contexts/Note.md"
        )
        with pytest.raises(ValueError, match="note_id or path is required"):
            await ObsidianNoteReadGateway.read_note(client)
        with pytest.raises(ValueError, match="note_id or path is required"):
            await ObsidianNoteReadGateway.read_note_raw(client)

    anyio.run(run_tools)

    assert [
        (call.method, str(call.url).removeprefix("http://backend:8000"))
        for call in calls
    ] == [
        ("GET", "/obsidian/notes?path=Alexandria%2FContexts%2FNote.md"),
        ("GET", "/obsidian/notes/note-1"),
        ("GET", "/obsidian/notes?raw=true&path=Alexandria%2FContexts%2FNote.md"),
    ]


def test_alexandria_api_client_reuses_persistent_async_client_and_recreates_after_close() -> (
    None
):
    """AlexandriaApiClient should reuse one httpx.AsyncClient per loop and recreate after aclose."""
    client, calls = _client()

    async def exercise_pool() -> None:
        assert client._client is None
        await client.get("/obsidian/notes", params={"path": "Alexandria/A.md"})
        first_underlying = client._client
        assert first_underlying is not None
        assert not first_underlying.is_closed
        await client.get("/obsidian/notes", params={"path": "Alexandria/B.md"})
        assert client._client is first_underlying
        await client.aclose()
        assert first_underlying.is_closed
        assert client._client is None
        await client.get("/obsidian/notes", params={"path": "Alexandria/C.md"})
        second_underlying = client._client
        assert second_underlying is not None
        assert second_underlying is not first_underlying
        await client.aclose()

    anyio.run(exercise_pool)
    assert len(calls) == 3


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
            TestClient(app) as http_client,
        ):
            response = http_client.get("/")
            assert response.status_code == 200
    finally:
        default_app.state.container.wire(packages=_ROUTER_PACKAGES)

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
        default_app.state.container.wire(packages=_ROUTER_PACKAGES)

    assert response.status_code == 200
    assert response.json()["result"]["serverInfo"]["name"] == "heterarchy-alexandria"


def test_mcp_v2_transport_security_allows_tunnel_host() -> None:
    """Non-local binds should explicitly disable localhost-only protection."""
    tunnel_security = mcp_transport_security(DEFAULT_MCP_TRANSPORT_HOST)

    assert tunnel_security is not None
    assert tunnel_security.enable_dns_rebinding_protection is False
    assert mcp_transport_security("localhost") is None


def test_fastmcp_server_registers_required_alexandria_tools() -> None:
    """MCP exposes only the exact Core-5 tools and excludes all retired tools."""
    client, _ = _client()
    server = build_mcp_server(client=client)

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
    assert {
        "alexandria_create_report_bundle",
        "alexandria_execute_managed_spec",
        "alexandria_rag_status",
        "alexandria_operational_readiness",
        "alexandria_recover",
        "alexandria_skill_contract_status",
        "alexandria_reindex_context_embeddings",
        "alexandria_maintenance_queue",
        "alexandria_memory_steward_readiness",
        "alexandria_memory_steward_refresh_current_compact",
        "alexandria_edit_memory_compact_draft",
        "alexandria_review_memory_compact_draft",
        "alexandria_apply_reviewed_memory_compact",
        "alexandria_get_memory_compact",
        "alexandria_create_note",
        "alexandria_update_note",
        "alexandria_repair_note",
        "alexandria_get_mutation_outcome",
        "alexandria_verify",
        "alexandria_graph_care",
        "alexandria_reindex_vault",
        "alexandria_temporal_compact_coverage",
        "alexandria_temporal_coverage",
        "alexandria_vault_move_plan",
    }.isdisjoint(names)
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
    server = build_mcp_server(client=client)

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


def test_mcp_toolset_revision_changes_when_tool_is_added() -> None:
    """Adding one tool must change the revision observed on tools/list."""
    client, _ = _client()
    base_server = build_mcp_server(client=client)
    extended_server = build_mcp_server(client=client)

    @extended_server.tool(name="alexandria_test_revision_probe")
    async def _revision_probe(marker: str) -> JSONValue:
        return marker

    base_revision = _observed_toolset_revision(anyio.run(base_server.list_tools))
    extended_revision = _observed_toolset_revision(
        anyio.run(extended_server.list_tools)
    )

    assert base_revision != extended_revision


def test_mcp_toolset_revision_changes_when_tool_schema_changes() -> None:
    """A same-named tool with a different input schema must move the revision."""
    client, _ = _client()
    first_server = build_mcp_server(client=client)
    second_server = build_mcp_server(client=client)

    @first_server.tool(name="alexandria_test_schema_probe")
    async def _schema_probe_compact(marker: str) -> JSONValue:
        return marker

    @second_server.tool(name="alexandria_test_schema_probe")
    async def _schema_probe_extended(marker: str, extra: int) -> JSONValue:
        return marker

    first_revision = _observed_toolset_revision(anyio.run(first_server.list_tools))
    second_revision = _observed_toolset_revision(anyio.run(second_server.list_tools))

    assert first_revision != second_revision


def test_mcp_toolset_revision_ignores_registration_order() -> None:
    """Registering the same additions in a different order keeps one revision."""
    client, _ = _client()
    first_server = build_mcp_server(client=client)
    second_server = build_mcp_server(client=client)

    @first_server.tool(name="alexandria_test_order_probe_a")
    async def _order_probe_a(marker: str) -> JSONValue:
        return marker

    @first_server.tool(name="alexandria_test_order_probe_b")
    async def _order_probe_b(marker: str) -> JSONValue:
        return marker

    @second_server.tool(name="alexandria_test_order_probe_b")
    async def _order_probe_b(marker: str) -> JSONValue:
        return marker

    @second_server.tool(name="alexandria_test_order_probe_a")
    async def _order_probe_a(marker: str) -> JSONValue:
        return marker

    first_revision = _observed_toolset_revision(anyio.run(first_server.list_tools))
    second_revision = _observed_toolset_revision(anyio.run(second_server.list_tools))

    assert first_revision == second_revision


def test_mcp_toolset_revision_normalizes_schema_key_order() -> None:
    """Dict key order inside an input schema cannot wiggle the revision."""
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
