"""Authentication gate for the public MCP Streamable HTTP mount."""

from __future__ import annotations

from http import HTTPStatus
from typing import Protocol

from starlette.types import Scope

from app.mcp_server.oauth_bearer_verifier import (
    OAuthBearerTokenError,
    OAuthBearerTokenVerifier,
)
from app.mcp_server.type_validate.oauth.auth_contracts import (
    MCP_OAUTH_PROTECTED_RESOURCE_PATH,
    McpHttpAuthResult,
)
from app.mcp_server.type_validate.oauth.mcp_auth_enums import (
    OAuthBearerErrorCode,
)


# protocol-contract: structural-seam
class McpHttpAuthGate(Protocol):
    """Authorize one ASGI request before it reaches the mounted MCP server."""

    async def authorize(self, scope: Scope) -> McpHttpAuthResult:
        """Return the authorization decision for one ASGI scope."""
        ...


class NoopMcpHttpAuthGate:
    """Allow requests directly when no outer bearer-JWT gate applies."""

    async def authorize(self, scope: Scope) -> McpHttpAuthResult:
        """Permit every ASGI request without consulting an external verifier."""
        del scope
        return McpHttpAuthResult(allowed=True)


class BearerJwtMcpHttpAuthGate:
    """Authorize public MCP HTTP requests with a required OAuth2 JWT verifier."""

    def __init__(self, verifier: OAuthBearerTokenVerifier) -> None:
        self._verifier = verifier

    async def authorize(self, scope: Scope) -> McpHttpAuthResult:
        """Authorize one ASGI HTTP request using a bearer JWT token."""
        if scope["type"] != "http":
            return McpHttpAuthResult(allowed=True)
        token = _bearer_token(scope)
        if token is None:
            return self._deny(scope, OAuthBearerErrorCode.INVALID_REQUEST)
        try:
            await self._verifier.verify(token)
        except OAuthBearerTokenError:
            return self._deny(scope, OAuthBearerErrorCode.INVALID_TOKEN)
        return McpHttpAuthResult(allowed=True)

    def _deny(
        self,
        scope: Scope,
        error_code: OAuthBearerErrorCode,
    ) -> McpHttpAuthResult:
        return McpHttpAuthResult(
            allowed=False,
            status_code=HTTPStatus.UNAUTHORIZED,
            detail="OAuth bearer token required",
            headers={"WWW-Authenticate": _www_authenticate(scope, error_code)},
        )


def _bearer_token(scope: Scope) -> str | None:
    headers = dict(scope.get("headers", []))
    raw_authorization = headers.get(b"authorization")
    if raw_authorization is None:
        return None
    try:
        authorization = raw_authorization.decode("utf-8")
    except UnicodeDecodeError:
        return None
    prefix = "Bearer "
    if not authorization.startswith(prefix):
        return None
    token = authorization[len(prefix) :].strip()
    return token or None


def _www_authenticate(scope: Scope, error_code: OAuthBearerErrorCode) -> str:
    metadata_url = f"{_request_origin(scope)}{MCP_OAUTH_PROTECTED_RESOURCE_PATH}"
    return (
        f'Bearer resource_metadata="{metadata_url}", '
        f'error="{error_code.value}", '
        'error_description="OAuth bearer token required"'
    )


def _request_origin(scope: Scope) -> str:
    headers = dict(scope.get("headers", []))
    forwarded_proto = _header_text(headers, b"x-forwarded-proto")
    forwarded_host = _header_text(headers, b"x-forwarded-host")
    scheme = forwarded_proto or str(scope.get("scheme", "http"))
    host = forwarded_host or _header_text(headers, b"host") or "localhost"
    return f"{scheme}://{host}"


def _header_text(headers: dict[bytes, bytes], key: bytes) -> str | None:
    value = headers.get(key)
    if value is None:
        return None
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return None
