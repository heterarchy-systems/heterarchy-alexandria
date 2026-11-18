"""Compose the concrete owners of local OAuth persistence operations."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mcp_server.local_oauth.persistence.local_oauth_authorization_repository import (
    LocalOAuthAuthorizationRepository,
)
from app.mcp_server.local_oauth.persistence.local_oauth_client_repository import (
    LocalOAuthClientRepository,
)
from app.mcp_server.local_oauth.persistence.local_oauth_grant_repository import (
    LocalOAuthGrantRepository,
)


@dataclass(frozen=True, slots=True)
class LocalMcpOAuthRepositories:
    """Actual OAuth stores sharing one application-owned session factory."""

    clients: LocalOAuthClientRepository
    authorizations: LocalOAuthAuthorizationRepository
    grants: LocalOAuthGrantRepository


def create_local_mcp_oauth_repositories(
    session_factory: async_sessionmaker[AsyncSession],
) -> LocalMcpOAuthRepositories:
    """Assemble the three persistence owners without opening a connection.

    Args:
        session_factory: Existing factory for the lifecycle-owned PostgreSQL pool.

    Returns:
        Concrete stores using the same session factory and mutation lock protocol.
    """
    return LocalMcpOAuthRepositories(
        clients=LocalOAuthClientRepository(session_factory=session_factory),
        authorizations=LocalOAuthAuthorizationRepository(
            session_factory=session_factory
        ),
        grants=LocalOAuthGrantRepository(session_factory=session_factory),
    )
