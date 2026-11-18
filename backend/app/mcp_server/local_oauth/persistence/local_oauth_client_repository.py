"""PostgreSQL persistence for dynamic OAuth clients and connection views."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mcp_server.local_oauth.contracts import (
    LocalOAuthClientConnectionRecord,
    LocalOAuthClientRecord,
)
from app.mcp_server.local_oauth.local_oauth_enums import (
    LocalOAuthClientConnectionStatus,
    LocalOAuthTokenKind,
)
from app.mcp_server.local_oauth.orm import (
    McpOAuthAuthorizationCodeORM,
    McpOAuthAuthorizationRequestORM,
    McpOAuthClientORM,
    McpOAuthTokenORM,
)
from app.mcp_server.local_oauth.persistence.oauth_mutation_lock import (
    lock_oauth_mutation,
)
from app.shared.types.extra_types import JSONObject, JSONValue


class LocalOAuthClientRepository:
    """Persist clients and provide their public-safe connection projections."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        """Create the client repository.

        Args:
            session_factory: Shared async SQLAlchemy session factory.
        """
        self._session_factory = session_factory

    async def save_client(
        self,
        client_id: str,
        client_secret_ciphertext: str | None,
        metadata: JSONObject,
        issued_at: int,
        secret_expires_at: int | None,
    ) -> None:
        """Persist one dynamic OAuth client registration.

        Args:
            client_id: Registered client identifier.
            client_secret_ciphertext: Encrypted client secret, when one exists.
            metadata: SDK client metadata stored with the registration.
            issued_at: Registration issue epoch.
            secret_expires_at: Client-secret expiry epoch, when one exists.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            session.add(
                McpOAuthClientORM(
                    client_id=client_id,
                    client_secret_ciphertext=client_secret_ciphertext,
                    client_metadata=metadata,
                    issued_at=issued_at,
                    secret_expires_at=secret_expires_at,
                )
            )

    async def get_client(self, client_id: str) -> LocalOAuthClientRecord | None:
        """Load one dynamic OAuth client registration.

        Args:
            client_id: Registered client identifier.

        Returns:
            The registered client record, or None when it is absent.
        """
        async with self._session_factory() as session:
            row = await session.get(entity=McpOAuthClientORM, ident=client_id)
        if row is None:
            return None
        return LocalOAuthClientRecord(
            client_id=row.client_id,
            client_secret_ciphertext=row.client_secret_ciphertext,
            metadata=_frozen_mapping(row.client_metadata),
            issued_at=row.issued_at,
            secret_expires_at=row.secret_expires_at,
        )

    async def list_client_connections(
        self,
        now: int,
    ) -> tuple[LocalOAuthClientConnectionRecord, ...]:
        """List registered clients with public-safe token status.

        Args:
            now: Current epoch used to classify token expiry.

        Returns:
            Operator-visible client connection records without token material.
        """
        async with self._session_factory() as session:
            client_rows = tuple(
                (await session.execute(select(McpOAuthClientORM))).scalars().all()
            )
            tokens_by_client: defaultdict[str, list[McpOAuthTokenORM]] = defaultdict(
                list
            )
            for token_row in (
                await session.execute(select(McpOAuthTokenORM))
            ).scalars():
                tokens_by_client[token_row.client_id].append(token_row)
        return tuple(
            LocalOAuthConnectionProjection.client_connection_record(
                client_row=client_row,
                token_rows=tokens_by_client.get(client_row.client_id, ()),
                now=now,
            )
            for client_row in client_rows
        )

    async def extend_client_refresh_tokens(
        self,
        client_id: str,
        extension_seconds: int,
        now: int,
    ) -> int:
        """Extend active refresh tokens from their current expiry.

        Args:
            client_id: Registered OAuth client identifier.
            extension_seconds: Duration added to each active refresh-token expiry.
            now: Current epoch; expired refresh tokens require reconnect.

        Returns:
            Number of refresh-token rows extended.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            rows = tuple(
                (
                    await session.execute(
                        select(McpOAuthTokenORM).where(
                            McpOAuthTokenORM.client_id == client_id,
                            McpOAuthTokenORM.token_kind
                            == LocalOAuthTokenKind.REFRESH.value,
                            McpOAuthTokenORM.revoked_at.is_(None),
                            McpOAuthTokenORM.expires_at > now,
                        )
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.expires_at += extension_seconds
            return len(rows)

    async def delete_client(self, client_id: str) -> bool:
        """Hard-delete one OAuth client and its linked rows atomically.

        Args:
            client_id: Registered OAuth client identifier.

        Returns:
            Whether a client registration row was removed.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            row = await session.get(entity=McpOAuthClientORM, ident=client_id)
            if row is None:
                return False
            for child_model in (
                McpOAuthAuthorizationRequestORM,
                McpOAuthAuthorizationCodeORM,
                McpOAuthTokenORM,
            ):
                await session.execute(
                    delete(child_model).where(child_model.client_id == client_id)
                )
            await session.delete(row)
            return True


class LocalOAuthConnectionProjection:
    """Map OAuth client and token rows to public-safe connection records."""

    @staticmethod
    def client_connection_record(
        client_row: McpOAuthClientORM,
        token_rows: Sequence[McpOAuthTokenORM],
        now: int,
    ) -> LocalOAuthClientConnectionRecord:
        """Build a connection record from one client and its token rows.

        Args:
            client_row: Client registration row.
            token_rows: Token rows associated with the client.
            now: Current epoch used to classify token expiry.

        Returns:
            Public-safe connection state for the client.
        """
        refresh_rows = tuple(
            row
            for row in token_rows
            if row.token_kind == LocalOAuthTokenKind.REFRESH.value
        )
        unrevoked_refresh_rows = tuple(
            row for row in refresh_rows if row.revoked_at is None
        )
        active_refresh_rows = tuple(
            row for row in unrevoked_refresh_rows if row.expires_at > now
        )
        active_access_rows = tuple(
            row
            for row in token_rows
            if row.token_kind == LocalOAuthTokenKind.ACCESS.value
            and row.revoked_at is None
            and row.expires_at > now
        )
        reference_row = LocalOAuthConnectionProjection.latest_token_row(
            active_refresh_rows or unrevoked_refresh_rows or refresh_rows
        )
        active_family_count = len({row.family_id for row in active_refresh_rows})
        return LocalOAuthClientConnectionRecord(
            client_id=client_row.client_id,
            client_name=LocalOAuthConnectionProjection.metadata_text(
                metadata=client_row.client_metadata,
                key="client_name",
            ),
            issued_at=client_row.issued_at,
            status=LocalOAuthConnectionProjection.connection_status(
                refresh_rows=refresh_rows,
                unrevoked_refresh_rows=unrevoked_refresh_rows,
                active_refresh_rows=active_refresh_rows,
            ),
            connected=bool(active_refresh_rows),
            scopes=LocalOAuthConnectionProjection.connection_scopes(
                metadata=client_row.client_metadata,
                token_row=reference_row,
            ),
            resource=None if reference_row is None else reference_row.resource,
            access_token_expires_at=LocalOAuthConnectionProjection.max_expires_at(
                active_access_rows
            ),
            refresh_token_expires_at=LocalOAuthConnectionProjection.max_expires_at(
                active_refresh_rows
            ),
            active_token_families=active_family_count,
        )

    @staticmethod
    def connection_status(
        refresh_rows: tuple[McpOAuthTokenORM, ...],
        unrevoked_refresh_rows: tuple[McpOAuthTokenORM, ...],
        active_refresh_rows: tuple[McpOAuthTokenORM, ...],
    ) -> LocalOAuthClientConnectionStatus:
        """Classify a client from its refresh-token lifecycle state.

        Args:
            refresh_rows: All refresh-token rows.
            unrevoked_refresh_rows: Refresh-token rows that are not revoked.
            active_refresh_rows: Unrevoked refresh tokens that have not expired.

        Returns:
            The public connection status for the client.
        """
        if active_refresh_rows:
            return LocalOAuthClientConnectionStatus.CONNECTED
        if unrevoked_refresh_rows:
            return LocalOAuthClientConnectionStatus.EXPIRED
        return LocalOAuthClientConnectionStatus.REGISTERED

    @staticmethod
    def connection_scopes(
        metadata: JSONObject,
        token_row: McpOAuthTokenORM | None,
    ) -> tuple[str, ...]:
        """Select scopes from the latest relevant token or client metadata.

        Args:
            metadata: Persisted SDK client metadata.
            token_row: Latest relevant refresh-token row, when available.

        Returns:
            Token scopes or the client's metadata scope fallback.
        """
        if token_row is not None:
            return tuple(token_row.scopes)
        scope = LocalOAuthConnectionProjection.metadata_text(
            metadata=metadata,
            key="scope",
        )
        if scope is None:
            return ()
        return tuple(item for item in scope.split() if item)

    @staticmethod
    def latest_token_row(
        token_rows: tuple[McpOAuthTokenORM, ...],
    ) -> McpOAuthTokenORM | None:
        """Return the first row with the greatest creation epoch.

        Args:
            token_rows: Candidate token rows in the original query order.

        Returns:
            Latest token row, or None when there are no rows.
        """
        if not token_rows:
            return None
        return max(token_rows, key=lambda row: row.created_at)

    @staticmethod
    def max_expires_at(token_rows: tuple[McpOAuthTokenORM, ...]) -> int | None:
        """Return the greatest token expiry in a group.

        Args:
            token_rows: Token rows to inspect.

        Returns:
            Greatest expiry epoch, or None when there are no rows.
        """
        if not token_rows:
            return None
        return max(row.expires_at for row in token_rows)

    @staticmethod
    def metadata_text(metadata: JSONObject, key: str) -> str | None:
        """Return non-empty text metadata for a key.

        Args:
            metadata: Persisted SDK client metadata.
            key: Metadata key to read.

        Returns:
            Non-empty string value, or None for absent or non-text values.
        """
        value = metadata.get(key)
        return value if isinstance(value, str) and value else None


def _frozen_mapping(value: JSONObject) -> Mapping[str, JSONValue]:
    """Freeze the metadata mapping while retaining its JSON values.

    Args:
        value: Persisted client metadata.

    Returns:
        A read-only outer mapping over the original JSON values.
    """
    return MappingProxyType(dict(value))
