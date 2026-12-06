"""Focused persistence for local MCP OAuth grant and token lifecycle."""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mcp_server.local_oauth.contracts import (
    LocalOAuthAuthorizationCodeRecord,
    LocalOAuthTokenRecord,
)
from app.mcp_server.local_oauth.local_oauth_enums import LocalOAuthTokenKind
from app.mcp_server.local_oauth.orm import (
    McpOAuthAuthorizationORM,
    McpOAuthTokenORM,
)
from app.mcp_server.local_oauth.persistence.oauth_mutation_lock import (
    lock_oauth_mutation,
)
from app.mcp_server.local_oauth.persistence.oauth_state_gc import (
    prune_oauth_authorizations,
    prune_oauth_tokens,
)


class LocalOAuthGrantRepository:
    """Persist OAuth authorization-code and token-family lifecycle state."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        """Create the OAuth repository.

        Args:
            session_factory: Async SQLAlchemy session factory.
        """
        self._session_factory = session_factory

    async def get_authorization_code(
        self,
        raw_code: str,
        code_hash: str,
        now: int,
    ) -> LocalOAuthAuthorizationCodeRecord | None:
        """Load one active authorization code by its hashed lookup key.

        Args:
            raw_code: Opaque authorization code value presented by the client.
            code_hash: SHA-256 hex digest of the authorization code for DB lookup.
            now: Current Unix epoch timestamp in seconds for expiry validation.

        Returns:
            Matching active authorization code record, or None when absent or expired.
        """
        async with self._session_factory() as session:
            row = await session.scalar(
                select(McpOAuthAuthorizationORM).where(
                    McpOAuthAuthorizationORM.code_hash == code_hash
                )
            )
        if row is None or row.expires_at <= now:
            return None
        return LocalOAuthAuthorizationCodeRecord(
            code=raw_code,
            client_id=row.client_id,
            scopes=tuple(row.scopes),
            code_challenge=row.code_challenge,
            redirect_uri=row.redirect_uri,
            redirect_uri_provided_explicitly=row.redirect_uri_provided_explicitly,
            resource=row.resource,
            expires_at=row.expires_at,
        )

    async def exchange_authorization_code(
        self,
        code_hash: str,
        access_token_hash: str,
        refresh_token_hash: str,
        family_id: str,
        access_expires_at: int,
        refresh_expires_at: int,
        now: int,
    ) -> LocalOAuthAuthorizationCodeRecord | None:
        """Consume a code and atomically persist its access/refresh token pair.

        Args:
            code_hash: SHA-256 hex digest of the authorization code being redeemed.
            access_token_hash: SHA-256 hex digest of the newly issued access token.
            refresh_token_hash: SHA-256 hex digest of the newly issued refresh token.
            family_id: Stable token-family identifier shared by the issued pair.
            access_expires_at: Access token expiration Unix epoch in seconds.
            refresh_expires_at: Refresh token expiration Unix epoch in seconds.
            now: Current Unix epoch timestamp in seconds.

        Returns:
            Consumed authorization code metadata, or None when unavailable or expired.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            await prune_oauth_authorizations(session=session, now=now)
            row = await session.scalar(
                select(McpOAuthAuthorizationORM).where(
                    McpOAuthAuthorizationORM.code_hash == code_hash
                )
            )
            if row is None or row.expires_at <= now:
                await prune_oauth_tokens(session=session, now=now)
                return None
            exchanged = LocalOAuthAuthorizationCodeRecord(
                code="",
                client_id=row.client_id,
                scopes=tuple(row.scopes),
                code_challenge=row.code_challenge,
                redirect_uri=row.redirect_uri,
                redirect_uri_provided_explicitly=(row.redirect_uri_provided_explicitly),
                resource=row.resource,
                expires_at=row.expires_at,
            )
            await session.delete(row)
            _add_token_pair(
                session=session,
                client_id=exchanged.client_id,
                scopes=list(exchanged.scopes),
                resource=exchanged.resource,
                family_id=family_id,
                access_token_hash=access_token_hash,
                refresh_token_hash=refresh_token_hash,
                access_expires_at=access_expires_at,
                refresh_expires_at=refresh_expires_at,
                now=now,
            )
            await session.flush()
            await prune_oauth_tokens(session=session, now=now)
            return exchanged

    async def get_token(
        self,
        raw_token: str,
        token_hash: str,
        token_kind: LocalOAuthTokenKind,
        now: int,
    ) -> LocalOAuthTokenRecord | None:
        """Load one active opaque token by its hashed lookup key.

        Args:
            raw_token: Opaque bearer or refresh token presented by the caller.
            token_hash: SHA-256 hex digest of the presented token.
            token_kind: Expected token kind (access or refresh).
            now: Current Unix epoch timestamp in seconds for expiry checks.

        Returns:
            Active token record when unrevoked and unexpired, otherwise None.
        """
        async with self._session_factory() as session:
            row = await session.get(entity=McpOAuthTokenORM, ident=token_hash)
        if (
            row is None
            or row.token_kind != token_kind.value
            or row.revoked_at is not None
            or row.expires_at <= now
        ):
            return None
        return LocalOAuthTokenRecord(
            token=raw_token,
            token_kind=token_kind,
            family_id=row.family_id,
            client_id=row.client_id,
            scopes=tuple(row.scopes),
            resource=row.resource,
            expires_at=row.expires_at,
        )

    async def rotate_refresh_token(
        self,
        old_refresh_hash: str,
        access_token_hash: str,
        refresh_token_hash: str,
        scopes: tuple[str, ...],
        access_expires_at: int,
        refresh_expires_at: int,
        now: int,
    ) -> LocalOAuthTokenRecord | None:
        """Revoke one token family and atomically issue its rotated pair.

        Args:
            old_refresh_hash: SHA-256 hex digest of the presented refresh token.
            access_token_hash: SHA-256 hex digest of the replacement access token.
            refresh_token_hash: SHA-256 hex digest of the replacement refresh token.
            scopes: Requested scope tuple validated as a subset of granted scopes.
            access_expires_at: Replacement access token expiration Unix epoch in seconds.
            refresh_expires_at: Replacement refresh token expiration Unix epoch in seconds.
            now: Current Unix epoch timestamp in seconds.

        Returns:
            Rotated refresh token record summary, or None when invalid or revoked.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            old_row = await session.get(entity=McpOAuthTokenORM, ident=old_refresh_hash)
            if (
                old_row is None
                or old_row.token_kind != LocalOAuthTokenKind.REFRESH.value
                or old_row.revoked_at is not None
                or old_row.expires_at <= now
                or not set(scopes).issubset(set(old_row.scopes))
            ):
                return None
            await session.execute(
                update(McpOAuthTokenORM)
                .where(
                    McpOAuthTokenORM.family_id == old_row.family_id,
                    McpOAuthTokenORM.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            _add_token_pair(
                session=session,
                client_id=old_row.client_id,
                scopes=list(scopes),
                resource=old_row.resource,
                family_id=old_row.family_id,
                access_token_hash=access_token_hash,
                refresh_token_hash=refresh_token_hash,
                access_expires_at=access_expires_at,
                refresh_expires_at=refresh_expires_at,
                now=now,
            )
            await session.flush()
            await prune_oauth_tokens(session=session, now=now)
            return LocalOAuthTokenRecord(
                token="",
                token_kind=LocalOAuthTokenKind.REFRESH,
                family_id=old_row.family_id,
                client_id=old_row.client_id,
                scopes=scopes,
                resource=old_row.resource,
                expires_at=refresh_expires_at,
            )

    async def revoke_token_family(self, token_hash: str, now: int) -> None:
        """Revoke both access and refresh tokens belonging to one family.

        Args:
            token_hash: SHA-256 hex digest of the access or refresh token to revoke.
            now: Current Unix epoch timestamp in seconds recorded as revoked_at.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            row = await session.get(entity=McpOAuthTokenORM, ident=token_hash)
            if row is not None:
                await session.execute(
                    update(McpOAuthTokenORM)
                    .where(
                        McpOAuthTokenORM.family_id == row.family_id,
                        McpOAuthTokenORM.revoked_at.is_(None),
                    )
                    .values(revoked_at=now)
                )
            await session.flush()
            await prune_oauth_tokens(session=session, now=now)


def _add_token_pair(
    session: AsyncSession,
    client_id: str,
    scopes: list[str],
    resource: str,
    family_id: str,
    access_token_hash: str,
    refresh_token_hash: str,
    access_expires_at: int,
    refresh_expires_at: int,
    now: int,
) -> None:
    """Stage a linked access and refresh token pair on the active session.

    Args:
        session: Active async database session owning the mutation transaction.
        client_id: Registered OAuth client identifier owning the token family.
        scopes: Granted OAuth scope strings persisted on both token rows.
        resource: Protected MCP resource URI bound to the token pair.
        family_id: Shared token-family identifier for rotation and revocation.
        access_token_hash: SHA-256 hex digest of the issued access token.
        refresh_token_hash: SHA-256 hex digest of the issued refresh token.
        access_expires_at: Access token expiration Unix epoch in seconds.
        refresh_expires_at: Refresh token expiration Unix epoch in seconds.
        now: Creation Unix epoch timestamp in seconds.
    """
    session.add_all(
        (
            McpOAuthTokenORM(
                token_hash=access_token_hash,
                token_kind=LocalOAuthTokenKind.ACCESS.value,
                family_id=family_id,
                client_id=client_id,
                scopes=list(scopes),
                resource=resource,
                expires_at=access_expires_at,
                revoked_at=None,
                created_at=now,
            ),
            McpOAuthTokenORM(
                token_hash=refresh_token_hash,
                token_kind=LocalOAuthTokenKind.REFRESH.value,
                family_id=family_id,
                client_id=client_id,
                scopes=list(scopes),
                resource=resource,
                expires_at=refresh_expires_at,
                revoked_at=None,
                created_at=now,
            ),
        )
    )
