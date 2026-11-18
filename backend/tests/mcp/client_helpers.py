"""Shared test clients for MCP backend-boundary tests."""

from __future__ import annotations

import httpx

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.platform.config.mcp_config import McpApiConfig
from app.shared.serialization.orjson_codec import dumps_json
from app.shared.types.extra_types import JSONValue


def make_mcp_client(
    response_payload: JSONValue | None = None,
) -> tuple[AlexandriaApiClient, list[httpx.Request]]:
    """Build a client that records backend requests and returns a fixed payload.

    Args:
        response_payload: JSON body returned for each request. Defaults to the
            generic successful response used by gateway contract tests.

    Returns:
        Client and its recorded backend requests.
    """
    calls: list[httpx.Request] = []
    payload = {"ok": True} if response_payload is None else response_payload

    async def fake_transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=dumps_json(payload))

    client = AlexandriaApiClient(
        McpApiConfig(base_url="http://backend:8000", timeout=12.0),
        transport=httpx.MockTransport(fake_transport),
    )
    return client, calls
