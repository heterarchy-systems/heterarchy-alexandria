"""MCP boundary regressions for the bounded maintenance DLQ lifecycle."""

from __future__ import annotations

import anyio
from tests.mcp.client_helpers import make_mcp_client as _client

from app.mcp_server.server_runtime import build_mcp_server
from app.mcp_server.tools.operations.maintenance_backend_gateway import (
    alexandria_maintenance_dlq_inspect,
    alexandria_maintenance_dlq_reconcile,
    alexandria_maintenance_dlq_retire,
    alexandria_maintenance_dlq_retry,
)
from app.shared.serialization.orjson_codec import loads_json


def test_dlq_inspect_reconcile_and_retry_keep_entry_id_in_one_path_segment() -> None:
    client, calls = _client()

    anyio.run(alexandria_maintenance_dlq_inspect, client, " 7/0 ")
    anyio.run(
        alexandria_maintenance_dlq_retry,
        client,
        " 7/0 ",
        True,
        "review",
    )
    anyio.run(alexandria_maintenance_dlq_reconcile, client, " 7/0 ")

    assert str(calls[0].url) == (
        "http://backend:8000/operations/maintenance/dead-letters/7%2F0"
    )
    assert str(calls[1].url) == (
        "http://backend:8000/operations/maintenance/dead-letters/7%2F0/retry"
    )
    assert loads_json(calls[1].content) == {"dry_run": True, "reason": "review"}
    assert str(calls[2].url).endswith("/dead-letters/7%2F0/reconcile")


def test_dlq_retire_sends_bounded_provenance_fields() -> None:
    client, calls = _client()

    anyio.run(
        alexandria_maintenance_dlq_retire,
        client,
        "7-0",
        "already reviewed",
        "NON_RETRYABLE",
        "operator",
    )

    assert calls[0].method == "POST"
    assert str(calls[0].url).endswith("/dead-letters/7-0/retire")
    assert loads_json(calls[0].content) == {
        "reason": "already reviewed",
        "classification": "NON_RETRYABLE",
        "retired_by": "operator",
    }


def test_mcp_registers_dlq_lifecycle_tools() -> None:
    client, calls = _client()
    server = build_mcp_server(client=client)
    names = {tool.name for tool in anyio.run(server.list_tools)}
    assert "alexandria_maintenance_queue" in names
    assert {
        "alexandria_maintenance_dlq_inspect",
        "alexandria_maintenance_dlq_retry",
        "alexandria_maintenance_dlq_reconcile",
        "alexandria_maintenance_dlq_retire",
    }.isdisjoint(names)

    queue_tool = server._tool_manager.get_tool("alexandria_maintenance_queue")
    assert queue_tool is not None
    anyio.run(
        queue_tool.run,
        {"action": "dlq_inspect", "entry_id": "7/0"},
        None,
        True,
    )
    assert str(calls[0].url) == (
        "http://backend:8000/operations/maintenance/dead-letters/7%2F0"
    )
