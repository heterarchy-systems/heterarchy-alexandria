"""MCP CLI launch and command-group registration tests."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Sequence
from enum import StrEnum

import click
from typer.main import get_command

from app import cli
from app.cli import mcp_server_commands as cli_mcp
from app.cli.gateways import (
    compact_http_gateway as cli_compact_gateway,
    gateway_url_helpers as cli_gateway_url_helpers,
    graph_http_gateway as cli_graph_gateway,
    notes_http_gateway as cli_notes_gateway,
    ops_http_gateway as cli_ops_gateway,
)
from app.cli.main import app as cli_app
from app.cli.type_validate.command_option_enums import (
    GraphCareAction,
    MaintenanceQueueAction,
    MutationOperationKindOption,
    RequiredMcpTool,
)
from app.cli.type_validate.mcp_protocol_payload_contracts import (
    decode_mcp_json_response,
    mcp_tool_names,
)
from app.mcp_server import server_runtime
from app.mcp_server.type_validate.mcp_transport_enums import McpTransport
from app.shared.serialization.orjson_codec import loads_json


class FakeMcpServer:
    """Tiny FastMCP stand-in for CLI launch verification."""

    def __init__(self) -> None:
        self.runs: list[tuple[str, dict[str, object]]] = []

    def run(self, transport: str = "stdio", **kwargs: object) -> None:
        """Record the requested MCP v2 transport configuration."""
        self.runs.append((transport, dict(kwargs)))


def test_cli_registers_canonical_command_groups_without_memory_steward(capsys) -> None:
    """Top-level CLI should register the 5 canonical groups and exclude retired memory-steward."""
    root_command = get_command(cli_app)
    assert isinstance(root_command, click.Group)
    registered_groups = set(root_command.commands)
    assert "memory-steward" not in registered_groups
    assert registered_groups == {"mcp", "compact", "notes", "graph", "ops"}

    assert cli.main(["memory-steward", "--help"]) == 2
    assert "No such command" in capsys.readouterr().err


def test_cli_gateways_defer_mcp_tools_and_server_runtime_import() -> None:
    """CLI and gateway imports should not load MCP tools or server_runtime just to render help."""
    deferred_modules = (
        "app.mcp_server.server_runtime",
        "app.mcp_server.tools.contexts.context_backend_gateway",
    )
    for target_module in deferred_modules:
        sys.modules.pop(target_module, None)

    cli_main_module = importlib.import_module("app.cli.main")
    for cli_module in (
        cli_gateway_url_helpers,
        cli_compact_gateway,
        cli_notes_gateway,
        cli_graph_gateway,
        cli_ops_gateway,
        cli_mcp,
        cli_main_module,
    ):
        importlib.reload(cli_module)

    for target_module in deferred_modules:
        assert target_module not in sys.modules


def test_cli_type_contracts_use_str_enums() -> None:
    """CLI transport, workflow action, and required MCP tool contracts should be StrEnum values."""
    for enum_cls in (
        McpTransport,
        RequiredMcpTool,
        GraphCareAction,
        MaintenanceQueueAction,
        MutationOperationKindOption,
    ):
        assert issubclass(enum_cls, StrEnum)
    assert [action.value for action in MaintenanceQueueAction] == [
        "queue_status",
        "jobs",
        "dlq_list",
        "dlq_inspect",
        "dlq_retry",
    ]
    assert [transport.value for transport in McpTransport] == [
        "stdio",
        "sse",
        "streamable-http",
    ]
    assert [tool.value for tool in RequiredMcpTool] == [
        "alexandria_context_brief",
        "alexandria_recall",
        "alexandria_read_note",
        "alexandria_verified_upsert",
        "alexandria_relate",
    ]


def test_mcp_runtime_main_runs_selected_transport(monkeypatch) -> None:
    """Runtime entrypoint should pass MCP v2 transport-owned options."""
    fake_server = FakeMcpServer()
    monkeypatch.setattr(
        server_runtime,
        "build_mcp_server",
        lambda transport_host=server_runtime.DEFAULT_MCP_TRANSPORT_HOST: fake_server,
    )

    exit_code = server_runtime.main(["--transport", "streamable-http"])

    assert exit_code == 0
    assert len(fake_server.runs) == 1
    transport, options = fake_server.runs[0]
    assert transport == "streamable-http"
    assert options["host"] == server_runtime.DEFAULT_MCP_TRANSPORT_HOST
    assert (
        options["streamable_http_path"]
        == server_runtime.DEFAULT_MCP_STREAMABLE_HTTP_PATH
    )
    assert options["json_response"] is True
    assert options["transport_security"] == server_runtime.mcp_transport_security(
        server_runtime.DEFAULT_MCP_TRANSPORT_HOST
    )


def test_cli_mcp_serve_defaults_to_stdio(monkeypatch) -> None:
    """Package CLI should keep the Hermes MCP launch contract available."""
    received: list[Sequence[str]] = []

    def fake_main(argv: Sequence[str] | None = None) -> int:
        received.append(tuple(argv or ()))
        return 0

    monkeypatch.setattr(server_runtime, "main", fake_main)

    exit_code = cli.main(["mcp", "serve"])

    assert exit_code == 0
    assert received == [("--transport", "stdio")]


def test_cli_mcp_smoke_tools_returns_zero_when_required_tools_exist(
    monkeypatch,
    capsys,
) -> None:
    """MCP smoke CLI should succeed when required live tools are exposed."""
    received: list[tuple[str | None, tuple[str, ...]]] = []

    async def fake_smoke(*, settings, mcp_url, required_tools: Sequence[str]):
        received.append((mcp_url, tuple(required_tools)))
        return {"ok": True, "missing_tools": [], "tool_count": 5}

    monkeypatch.setattr(cli_mcp, "_mcp_smoke_tools", fake_smoke)

    exit_code = cli.main(["mcp", "smoke-tools"])

    assert exit_code == 0
    assert received == [
        (
            None,
            (
                "alexandria_context_brief",
                "alexandria_recall",
                "alexandria_read_note",
                "alexandria_verified_upsert",
                "alexandria_relate",
            ),
        )
    ]
    assert loads_json(capsys.readouterr().out) == {
        "ok": True,
        "missing_tools": [],
        "tool_count": 5,
    }


def test_cli_mcp_smoke_tools_returns_attention_exit_when_tools_are_missing(
    monkeypatch,
    capsys,
) -> None:
    """MCP smoke CLI should fail non-zero when requested tools are missing."""
    received: list[tuple[str | None, tuple[str, ...]]] = []

    async def fake_smoke(*, settings, mcp_url, required_tools: Sequence[str]):
        received.append((mcp_url, tuple(required_tools)))
        return {
            "ok": False,
            "missing_tools": ["alexandria_recall"],
            "tool_count": 4,
        }

    monkeypatch.setattr(cli_mcp, "_mcp_smoke_tools", fake_smoke)

    exit_code = cli.main(
        [
            "mcp",
            "smoke-tools",
            "--mcp-url",
            "http://backend:8000/mcp/",
            "--required-tool",
            "alexandria_recall",
        ]
    )

    assert exit_code == 2
    assert received == [("http://backend:8000/mcp/", ("alexandria_recall",))]
    assert loads_json(capsys.readouterr().out) == {
        "ok": False,
        "missing_tools": ["alexandria_recall"],
        "tool_count": 4,
    }


def test_cli_mcp_tools_response_parser_accepts_json_and_sse_payloads() -> None:
    """MCP smoke parser should handle JSON and SSE tools/list responses."""
    json_payload = (
        '{"jsonrpc":"2.0","id":2,"result":{"tools":'
        '[{"name":"alexandria_context_brief"}]}}'
    )
    sse_payload = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":2,"result":{"tools":'
        '[{"name":"alexandria_recall"}]}}\n\n'
    )

    json_tools = mcp_tool_names(decode_mcp_json_response(json_payload))
    sse_tools = mcp_tool_names(decode_mcp_json_response(sse_payload))

    assert json_tools == {"alexandria_context_brief"}
    assert sse_tools == {"alexandria_recall"}


def test_mcp_tool_names_uses_validated_tool_objects_only() -> None:
    """MCP tools/list parsing should ignore malformed tool entries."""
    payload = {
        "result": {
            "tools": [
                {"name": "alexandria_context_brief"},
                {"title": "missing name"},
                "not-an-object",
            ]
        }
    }

    assert mcp_tool_names(payload) == {"alexandria_context_brief"}
