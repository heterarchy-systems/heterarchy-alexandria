"""Deterministic write-flow pruning for expired and consumed local OAuth state."""

from __future__ import annotations

from sqlalchemy import and_, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.mcp_server.local_oauth.local_oauth_enums import LocalOAuthTokenKind
from app.mcp_server.local_oauth.orm import (
    McpOAuthAuthorizationORM,
    McpOAuthPairingCodeORM,
    McpOAuthTokenORM,
)


async def prune_oauth_authorizations(session: AsyncSession, *, now: int) -> None:
    """Remove expired authorization requests and issued codes.

    Args:
        session: Active async database session under the OAuth mutation lock.
        now: Current Unix epoch seconds.
    """
    await session.execute(
        delete(McpOAuthAuthorizationORM).where(
            McpOAuthAuthorizationORM.expires_at <= now
        )
    )


async def prune_expired_oauth_pairing_codes(session: AsyncSession, *, now: int) -> None:
    """Remove expired pairing codes.

    Args:
        session: Active async database session under the OAuth mutation lock.
        now: Current Unix epoch seconds.
    """
    await session.execute(
        delete(McpOAuthPairingCodeORM).where(McpOAuthPairingCodeORM.expires_at <= now)
    )


async def prune_all_oauth_pairing_codes(session: AsyncSession) -> None:
    """Remove every prior pairing code before issuing a replacement code.

    Args:
        session: Active async database session under the OAuth mutation lock.
    """
    await session.execute(delete(McpOAuthPairingCodeORM))


async def prune_oauth_tokens(session: AsyncSession, *, now: int) -> None:
    """Remove expired and previously revoked OAuth tokens deterministically.

    Expired access tokens are always removed immediately. Revoked tokens are
    removed once expired or once ``now`` advances past ``revoked_at`` so
    same-timestamp concurrent revocation races observe deterministic counts
    while never accumulating rows. Expired unrevoked refresh tokens are removed
    whenever the client has an active or newer unrevoked refresh token,
    preserving at most one latest expired marker per disconnected client so
    connection listings continue reporting ``EXPIRED`` instead of ``REGISTERED``.

    Args:
        session: Active async database session under the OAuth mutation lock.
        now: Current Unix epoch seconds.
    """
    newer_refresh = aliased(McpOAuthTokenORM)
    has_newer_unrevoked_refresh = exists(
        select(1).where(
            newer_refresh.client_id == McpOAuthTokenORM.client_id,
            newer_refresh.token_kind == LocalOAuthTokenKind.REFRESH.value,
            newer_refresh.revoked_at.is_(None),
            or_(
                newer_refresh.expires_at > now,
                newer_refresh.created_at > McpOAuthTokenORM.created_at,
                and_(
                    newer_refresh.created_at == McpOAuthTokenORM.created_at,
                    newer_refresh.token_hash > McpOAuthTokenORM.token_hash,
                ),
            ),
        )
    )
    await session.execute(
        delete(McpOAuthTokenORM).where(
            or_(
                and_(
                    McpOAuthTokenORM.token_kind == LocalOAuthTokenKind.ACCESS.value,
                    McpOAuthTokenORM.expires_at <= now,
                ),
                and_(
                    McpOAuthTokenORM.revoked_at.is_not(None),
                    or_(
                        McpOAuthTokenORM.revoked_at < now,
                        McpOAuthTokenORM.expires_at <= now,
                    ),
                ),
                and_(
                    McpOAuthTokenORM.token_kind == LocalOAuthTokenKind.REFRESH.value,
                    McpOAuthTokenORM.revoked_at.is_(None),
                    McpOAuthTokenORM.expires_at <= now,
                    has_newer_unrevoked_refresh,
                ),
            )
        )
    )
