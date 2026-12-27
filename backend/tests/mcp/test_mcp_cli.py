"""MCP CLI launch and command-group registration tests."""

from __future__ import annotations


import httpx

from app import cli
from app.cli.type_validate.mcp_protocol_payload_contracts import (
    decode_mcp_json_response,
    mcp_tool_schemas,
)
from app.shared.serialization.orjson_codec import loads_json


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
