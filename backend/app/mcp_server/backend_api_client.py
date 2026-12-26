"""Async HTTP backend client for heterarchy-alexandria MCP tools."""

from __future__ import annotations

import httpx

from app.mcp_server.type_validate.oauth.config_contracts import McpApiConfig
from app.shared.serialization.orjson_codec import dumps_json
from app.shared.types.extra_types import JSONObject, JSONValue
from app.shared.utils.http_helpers.json_payloads import (
    decode_json_body,
    extract_json_error_message,
)

HttpHeaders = dict[str, str]
type QueryParamValue = bool | float | int | str | None


class AlexandriaApiError(Exception):
    """Backend HTTP error surfaced to MCP tools."""

    def __init__(self, status_code: int, message: str) -> None:
        """Initialize an API error.

        Args:
            status_code: HTTP status code or zero for transport failures.
        """
        self.status_code = status_code
        self.message = message
        super().__init__(f"HTTP {status_code}: {message}")


class AlexandriaApiClient:
    """Async HTTP client for backend API calls, owned by one event loop."""

    def __init__(
        self,
        settings: McpApiConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=settings.base_url,
            timeout=httpx.Timeout(settings.timeout),
            transport=transport,
        )

    async def aclose(self) -> None:
        """Close pooled connections, in the event loop that opened them."""
        await self._client.aclose()

    async def get(self, path: str, params: JSONObject | None = None) -> JSONValue:
        """Send a GET request to the backend."""
        return await self._request("GET", path, None, params)

    async def post(self, path: str, payload: JSONObject) -> JSONValue:
        """Send a POST request to the backend."""
        return await self._request("POST", path, payload, None)

    async def _request(
        self,
        method: str,
        path: str,
        payload: JSONValue | None,
        params: JSONObject | None,
    ) -> JSONValue:
        """Send an HTTP request and decode its JSON response."""
        request_body = None if payload is None else dumps_json(payload)
        headers: HttpHeaders = {"Accept": "application/json"}
        if request_body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = await self._client.request(
                method,
                path,
                params=_query_params(params),
                content=request_body,
                headers=headers,
            )
        except httpx.RequestError as exc:
            message = str(exc)
            raise AlexandriaApiError(0, message) from exc
        if response.status_code < 200 or response.status_code >= 300:
            message = extract_json_error_message(response.content)
            raise AlexandriaApiError(response.status_code, message)
        return decode_json_body(response.content)


def _query_params(params: JSONObject | None) -> list[tuple[str, QueryParamValue]]:
    """Flatten a JSON parameter mapping into httpx query-parameter tuples."""
    if params is None:
        return []
    compact: list[tuple[str, QueryParamValue]] = []
    for key, value in params.items():
        if value is None or isinstance(value, dict):
            continue
        if isinstance(value, list):
            compact.extend((key, str(item)) for item in value)
            continue
        if isinstance(value, bool):
            compact.append((key, "true" if value else "false"))
            continue
        compact.append((key, str(value)))
    return compact
