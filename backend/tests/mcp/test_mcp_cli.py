"""MCP CLI launch and command-group registration tests."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Sequence

import httpx

from app import cli
from app.cli import mcp_server_commands as cli_mcp
from app.cli.gateways import (
    compact_http_gateway as cli_compact_gateway,
    gateway_url_helpers as cli_gateway_url_helpers,
    graph_http_gateway as cli_graph_gateway,
    notes_http_gateway as cli_notes_gateway,
    ops_http_gateway as cli_ops_gateway,
)
from app.cli.type_validate.mcp_protocol_payload_contracts import (
    decode_mcp_json_response,
    mcp_tool_schemas,
)
from app.mcp_server import server_runtime
from app.shared.serialization.orjson_codec import loads_json


class FakeMcpServer:
    """Tiny FastMCP stand-in for CLI launch verification."""

    def __init__(self) -> None:
        self.runs: list[tuple[str, dict[str, object]]] = []

    def run(self, transport: str = "stdio", **kwargs: object) -> None:
        """Record the requested MCP v2 transport configuration."""
        self.runs.append((transport, dict(kwargs)))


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


def test_mcp_runtime_main_runs_selected_transport(monkeypatch) -> None:
    """Runtime entrypoint should pass MCP v2 transport-owned options."""
    fake_server = FakeMcpServer()
    monkeypatch.setattr(
        server_runtime,
        "build_mcp_server",
        lambda gateway, local_oauth_runtime: fake_server,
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


def test_cli_smoke_distinguishes_missing_inputs_without_calling_tools(
    monkeypatch, capsys
) -> None:
    """Exercise actual CLI parsing and HTTP, including a local ref and malformed entries."""
    calls: list[str] = []
    descriptors = [
        {
            "name": "brief",
            "inputSchema": {"properties": {"after": {"type": ["string", "null"]}}},
        },
        {
            "name": "recall",
            "inputSchema": {
                "properties": {"request": {"$ref": "#/$defs/Request"}},
                "$defs": {
                    "Request": {"properties": {"exact_only": {"type": "boolean"}}}
                },
            },
        },
        {
            "name": "broken",
            "inputSchema": {
                "$ref": "#/$defs/Cycle",
                "$defs": {"Cycle": {"$ref": "#/$defs/Cycle"}},
            },
        },
        {"title": "no name"},
        "not an object",
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/mcp/":
            return httpx.Response(307, headers={"Location": "/mcp"})
        assert request.url.path == "/mcp"
        method = loads_json(request.content.decode())["method"]
        calls.append(method)
        if method == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1})
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": 2, "result": {"tools": descriptors}}
        )

    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: original(transport=httpx.MockTransport(handle), **kw),
    )
    base = [
        "mcp",
        "smoke-tools",
        "--mcp-url",
        "http://backend:8000/mcp/",
        "--required-tool",
        "brief",
    ]
    assert cli.main(base) == 0
    assert loads_json(capsys.readouterr().out) == {
        "ok": True,
        "mcp_url": "http://backend:8000/mcp",
        "tool_count": 3,
        "required_tools": ["brief"],
        "missing_tools": [],
    }
    inputs = [
        "--required-input",
        "brief.after",
        "--required-input",
        "recall.request.exact_only",
    ]
    assert cli.main(base + inputs) == 0
    assert loads_json(capsys.readouterr().out)["required_inputs"] == inputs[1::2]
    assert (
        cli.main(
            [
                *base,
                "--required-tool",
                "absent",
                "--required-input",
                "recall.request.missing",
                "--required-input",
                "broken.input",
            ]
        )
        == 2
    )
    failed = loads_json(capsys.readouterr().out)
    assert failed["missing_tools"] == ["absent"]
    assert failed["missing_inputs"] == ["recall.request.missing"]
    assert failed["invalid_inputs"] == ["broken.input"]
    assert calls == ["initialize", "tools/list"] * 3


def test_cli_smoke_decodes_event_stream_tools() -> None:
    stream = 'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"recall"}]}}\n\n'
    assert set(mcp_tool_schemas(decode_mcp_json_response(stream))) == {"recall"}
