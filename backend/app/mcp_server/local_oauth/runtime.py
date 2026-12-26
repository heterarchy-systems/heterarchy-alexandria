"""Runtime assembly for Alexandria's self-hosted MCP OAuth server."""

from __future__ import annotations

from dataclasses import dataclass

from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from pydantic import AnyHttpUrl

from app.mcp_server.local_oauth.contracts import LocalMcpOAuthSettings
from app.mcp_server.local_oauth.provider import LocalMcpOAuthProvider
from app.mcp_server.local_oauth.provider_approval import (
    LocalMcpOAuthApprovalService,
)
from app.mcp_server.local_oauth.provider_connections import (
    LocalMcpOAuthConnectionService,
)
from app.mcp_server.local_oauth.repository import (
    create_local_mcp_oauth_repositories,
)
from app.mcp_server.type_validate.oauth.config_contracts import LocalOAuth2Settings
from app.shared.infrastructure.database import Database
from app.shared.security.secret_cipher import SecretCipher


@dataclass(frozen=True, slots=True)
class LocalMcpOAuthRuntime:
    """Provider and FastMCP auth settings over durable OAuth stores."""

    provider: LocalMcpOAuthProvider
    auth_settings: AuthSettings
    approval_service: LocalMcpOAuthApprovalService
    connections_service: LocalMcpOAuthConnectionService


def build_local_mcp_oauth_runtime(
    config: LocalOAuth2Settings,
    database: Database,
    secret_cipher: SecretCipher,
) -> LocalMcpOAuthRuntime:
    """Build self-hosted OAuth runtime from validated local OAuth2 settings.

    Args:
        config: Validated non-null local OAuth2 settings.
        database: Lifecycle-owned database resource.
    """
    issuer = config.issuer
    resource = config.resource
    approval_key = config.approval_key
    required_scopes = config.required_scopes
    default_scopes = config.default_scopes
    repositories = create_local_mcp_oauth_repositories(
        session_factory=database.session_factory()
    )
    settings = LocalMcpOAuthSettings(
        issuer_url=issuer,
        resource_url=resource,
        required_scopes=required_scopes,
        default_scopes=default_scopes,
        access_token_ttl_seconds=config.access_token_ttl_seconds,
        refresh_token_ttl_seconds=config.refresh_token_ttl_seconds,
        authorization_code_ttl_seconds=config.authorization_code_ttl_seconds,
        approval_ttl_seconds=config.approval_ttl_seconds,
        pairing_code_ttl_seconds=config.pairing_code_ttl_seconds,
        max_approval_attempts=config.max_approval_attempts,
        approval_key=approval_key,
    )
    provider = LocalMcpOAuthProvider(
        clients=repositories.clients,
        authorizations=repositories.authorizations,
        grants=repositories.grants,
        secret_cipher=secret_cipher,
        settings=settings,
    )
    approval_service = LocalMcpOAuthApprovalService(
        authorizations=repositories.authorizations,
        settings=settings,
    )
    connections_service = LocalMcpOAuthConnectionService(
        clients=repositories.clients,
        settings=settings,
    )
    auth_settings = AuthSettings(
        issuer_url=AnyHttpUrl(issuer),
        resource_server_url=AnyHttpUrl(resource),
        # Local tokens are always issued for this resource; refuse any other.
        validate_token_resource=True,
        required_scopes=list(required_scopes),
        client_registration_options=ClientRegistrationOptions(
            enabled=True,
            valid_scopes=list(default_scopes),
            default_scopes=list(default_scopes),
        ),
        revocation_options=RevocationOptions(enabled=True),
    )
    return LocalMcpOAuthRuntime(
        provider=provider,
        auth_settings=auth_settings,
        approval_service=approval_service,
        connections_service=connections_service,
    )
