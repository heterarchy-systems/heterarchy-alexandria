"""Factory for MCP HTTP authentication gate wiring."""

from __future__ import annotations

from app.mcp_server.http_auth_gate import (
    BearerJwtMcpHttpAuthGate,
    McpHttpAuthGate,
    NoopMcpHttpAuthGate,
)
from app.mcp_server.oauth_bearer_verifier import (
    OAuthBearerTokenVerifier,
    OAuthBearerVerifierConfig,
)
from app.mcp_server.type_validate.oauth.config_contracts import (
    ExternalOAuth2Settings,
    LocalOAuth2Settings,
    McpAuthSettings,
    NoAuthSettings,
)


def build_mcp_http_auth_gate(settings: McpAuthSettings) -> McpHttpAuthGate:
    """Build the public MCP HTTP auth gate from discriminated auth settings.

    In ``LocalOAuth2Settings`` mode, bearer authentication is enforced inside the
    mounted FastMCP sub-application's ``local_oauth_runtime.provider``; the outer
    mount therefore uses ``NoopMcpHttpAuthGate`` explicitly.
    """
    if isinstance(settings, (NoAuthSettings, LocalOAuth2Settings)):
        return NoopMcpHttpAuthGate()
    if isinstance(settings, ExternalOAuth2Settings):
        verifier_config = OAuthBearerVerifierConfig(
            issuer=settings.issuer,
            audience=settings.audience,
            jwks_url=settings.jwks_url,
            required_scopes=settings.required_scopes,
        )
        return BearerJwtMcpHttpAuthGate(OAuthBearerTokenVerifier(verifier_config))
    raise TypeError(f"Unsupported MCP auth settings: {type(settings).__name__}")
