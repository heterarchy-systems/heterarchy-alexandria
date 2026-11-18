"""Focused persistence for local MCP OAuth grant and token lifecycle."""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mcp_server.local_oauth.contracts import (
    LocalOAuthAuthorizationCodeRecord,
    LocalOAuthTokenRecord,
)
from app.mcp_server.local_oauth.local_oauth_enums import LocalOAuthTokenKind
from app.mcp_server.local_oauth.orm import (
    McpOAuthAuthorizationCodeORM,
    McpOAuthTokenORM,
)
from app.mcp_server.local_oauth.persistence.oauth_mutation_lock import (
    lock_oauth_mutation,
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
            raw_code: Value supplied to get_authorization_code.
            code_hash: Value supplied to get_authorization_code.
            now: Value supplied to get_authorization_code.
        Returns:
            LocalOAuthAuthorizationCodeRecord | None: Value produced by get_authorization_code."""
        async with self._session_factory() as session:
            row = await session.get(
                entity=McpOAuthAuthorizationCodeORM, ident=code_hash
            )
        if row is None or row.consumed_at is not None or row.expires_at <= now:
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
            code_hash: Value supplied to exchange_authorization_code.
            access_token_hash: Value supplied to exchange_authorization_code.
            refresh_token_hash: Value supplied to exchange_authorization_code.
            family_id: Value supplied to exchange_authorization_code.
            access_expires_at: Value supplied to exchange_authorization_code.
            refresh_expires_at: Value supplied to exchange_authorization_code.
            now: Value supplied to exchange_authorization_code.
        Returns:
            LocalOAuthAuthorizationCodeRecord | None: Value produced by exchange_authorization_code."""
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            row = await session.get(
                entity=McpOAuthAuthorizationCodeORM, ident=code_hash
            )
            if row is None or row.consumed_at is not None or row.expires_at <= now:
                return None
            row.consumed_at = now
            _add_token_pair(
                session=session,
                client_id=row.client_id,
                scopes=row.scopes,
                resource=row.resource,
                family_id=family_id,
                access_token_hash=access_token_hash,
                refresh_token_hash=refresh_token_hash,
                access_expires_at=access_expires_at,
                refresh_expires_at=refresh_expires_at,
                now=now,
            )
            return LocalOAuthAuthorizationCodeRecord(
                code="",
                client_id=row.client_id,
                scopes=tuple(row.scopes),
                code_challenge=row.code_challenge,
                redirect_uri=row.redirect_uri,
                redirect_uri_provided_explicitly=(row.redirect_uri_provided_explicitly),
                resource=row.resource,
                expires_at=row.expires_at,
            )

    async def get_token(
        self,
        raw_token: str,
        token_hash: str,
        token_kind: LocalOAuthTokenKind,
        now: int,
    ) -> LocalOAuthTokenRecord | None:
        """Load one active opaque token by its hashed lookup key.

        Args:
            raw_token: Value supplied to get_token.
            token_hash: Value supplied to get_token.
            token_kind: Value supplied to get_token.
            now: Value supplied to get_token.
        Returns:
            LocalOAuthTokenRecord | None: Value produced by get_token."""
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
            old_refresh_hash: Value supplied to rotate_refresh_token.
            access_token_hash: Value supplied to rotate_refresh_token.
            refresh_token_hash: Value supplied to rotate_refresh_token.
            scopes: Value supplied to rotate_refresh_token.
            access_expires_at: Value supplied to rotate_refresh_token.
            refresh_expires_at: Value supplied to rotate_refresh_token.
            now: Value supplied to rotate_refresh_token.
        Returns:
            LocalOAuthTokenRecord | None: Value produced by rotate_refresh_token."""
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
            token_hash: Value supplied to revoke_token_family.
            now: Value supplied to revoke_token_family."""
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            row = await session.get(entity=McpOAuthTokenORM, ident=token_hash)
            if row is None:
                return
            await session.execute(
                update(McpOAuthTokenORM)
                .where(
                    McpOAuthTokenORM.family_id == row.family_id,
                    McpOAuthTokenORM.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )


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
    """Execute add token pair.

    Args:
        session: Active session used by this operation.
        client_id: Identifier for client.
        scopes: Scopes used by this operation.
        resource: Resource used by this operation.
        family_id: Identifier for family.
        access_token_hash: Access token hash used by this operation.
        refresh_token_hash: Refresh token hash used by this operation.
        access_expires_at: Access expires at used by this operation.
        refresh_expires_at: Refresh expires at used by this operation.
        now: Now used by this operation.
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
