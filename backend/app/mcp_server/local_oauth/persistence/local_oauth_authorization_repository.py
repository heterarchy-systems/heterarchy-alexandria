"""PostgreSQL persistence for local OAuth approval and pairing state."""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.mcp_server.local_oauth.contracts import (
    LocalOAuthAuthorizationCodeRecord,
    LocalOAuthAuthorizationRequestRecord,
)
from app.mcp_server.local_oauth.orm import (
    McpOAuthAuthorizationCodeORM,
    McpOAuthAuthorizationRequestORM,
    McpOAuthPairingCodeORM,
)
from app.mcp_server.local_oauth.persistence.oauth_mutation_lock import (
    lock_oauth_mutation,
)


class LocalOAuthAuthorizationRepository:
    """Persist pending authorization and one-time local pairing state."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        """Create the authorization repository.

        Args:
            session_factory: Shared async SQLAlchemy session factory.
        """
        self._session_factory = session_factory

    async def create_authorization_request(
        self,
        record: LocalOAuthAuthorizationRequestRecord,
    ) -> None:
        """Persist one pending operator approval request.

        Args:
            record: Authorization request to persist.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            session.add(
                McpOAuthAuthorizationRequestORM(
                    request_id=record.request_id,
                    client_id=record.client_id,
                    client_name=record.client_name,
                    state=record.state,
                    scopes=list(record.scopes),
                    code_challenge=record.code_challenge,
                    redirect_uri=record.redirect_uri,
                    redirect_uri_provided_explicitly=(
                        record.redirect_uri_provided_explicitly
                    ),
                    resource=record.resource,
                    expires_at=record.expires_at,
                    approval_attempts=record.approval_attempts,
                    consumed_at=record.consumed_at,
                )
            )

    async def get_authorization_request(
        self,
        request_id: str,
    ) -> LocalOAuthAuthorizationRequestRecord | None:
        """Load one pending operator approval request.

        Args:
            request_id: Authorization request identifier.

        Returns:
            The request record, or None when it is absent.
        """
        async with self._session_factory() as session:
            row = await session.get(
                entity=McpOAuthAuthorizationRequestORM, ident=request_id
            )
        return None if row is None else _authorization_request_record(row)

    async def record_failed_approval(
        self,
        request_id: str,
        now: int,
        max_approval_attempts: int,
    ) -> int:
        """Increment a pending request's failed approval attempts up to its limit.

        Args:
            request_id: Authorization request identifier.
            now: Current epoch used to reject expired requests.
            max_approval_attempts: Attempt limit enforced under the mutation lock.

        Returns:
            Updated attempt count, or zero when the request is not pending.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            row = await session.get(
                entity=McpOAuthAuthorizationRequestORM, ident=request_id
            )
            if row is None or row.consumed_at is not None or row.expires_at <= now:
                return 0
            if row.approval_attempts >= max_approval_attempts:
                return row.approval_attempts
            row.approval_attempts += 1
            return row.approval_attempts

    async def create_pairing_code(
        self,
        code_hash: str,
        expires_at: int,
        now: int,
    ) -> None:
        """Replace active pairing codes with one new hashed code.

        Args:
            code_hash: SHA-256 lookup value for the code.
            expires_at: Pairing-code expiry epoch.
            now: Current epoch.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            await session.execute(
                update(McpOAuthPairingCodeORM)
                .where(McpOAuthPairingCodeORM.consumed_at.is_(None))
                .values(consumed_at=now)
            )
            session.add(
                McpOAuthPairingCodeORM(
                    code_hash=code_hash,
                    expires_at=expires_at,
                    consumed_at=None,
                    created_at=now,
                )
            )

    async def approve_authorization_request(
        self,
        request_id: str,
        code: str,
        code_hash: str,
        code_expires_at: int,
        now: int,
        max_approval_attempts: int,
        pairing_code_hash: str | None = None,
    ) -> LocalOAuthAuthorizationCodeRecord | None:
        """Consume an approval request and atomically create its code.

        Args:
            request_id: Authorization request identifier.
            code: Raw code returned to the provider after persistence.
            code_hash: Hashed authorization code lookup value.
            code_expires_at: Authorization code expiry epoch.
            now: Current epoch for expiry and consume checks.
            max_approval_attempts: Attempt limit enforced under the mutation lock.
            pairing_code_hash: Pairing-code lookup hash required when present.

        Returns:
            Persisted authorization code, or None when approval is no longer valid.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            request_row = await session.get(
                entity=McpOAuthAuthorizationRequestORM,
                ident=request_id,
            )
            if (
                request_row is None
                or request_row.consumed_at is not None
                or request_row.expires_at <= now
                or request_row.approval_attempts >= max_approval_attempts
            ):
                return None
            if pairing_code_hash is not None:
                pairing_row = await session.get(
                    entity=McpOAuthPairingCodeORM,
                    ident=pairing_code_hash,
                )
                if (
                    pairing_row is None
                    or pairing_row.consumed_at is not None
                    or pairing_row.expires_at <= now
                ):
                    return None
                pairing_row.consumed_at = now
            request_row.consumed_at = now
            session.add(
                McpOAuthAuthorizationCodeORM(
                    code_hash=code_hash,
                    client_id=request_row.client_id,
                    scopes=list(request_row.scopes),
                    code_challenge=request_row.code_challenge,
                    redirect_uri=request_row.redirect_uri,
                    redirect_uri_provided_explicitly=(
                        request_row.redirect_uri_provided_explicitly
                    ),
                    resource=request_row.resource,
                    expires_at=code_expires_at,
                    consumed_at=None,
                )
            )
            return LocalOAuthAuthorizationCodeRecord(
                code=code,
                client_id=request_row.client_id,
                scopes=tuple(request_row.scopes),
                code_challenge=request_row.code_challenge,
                redirect_uri=request_row.redirect_uri,
                redirect_uri_provided_explicitly=(
                    request_row.redirect_uri_provided_explicitly
                ),
                resource=request_row.resource,
                expires_at=code_expires_at,
            )

    async def deny_authorization_request(
        self,
        request_id: str,
        now: int,
        max_approval_attempts: int,
        pairing_code_hash: str | None = None,
    ) -> bool:
        """Consume one pending request without issuing a code.

        Args:
            request_id: Authorization request identifier.
            now: Current epoch for expiry and consume checks.
            max_approval_attempts: Attempt limit enforced under the mutation lock.
            pairing_code_hash: Pairing-code lookup hash required when present.

        Returns:
            Whether the pending request and optional pairing code were consumed.
        """
        async with self._session_factory() as session, session.begin():
            await lock_oauth_mutation(session=session)
            row = await session.get(
                entity=McpOAuthAuthorizationRequestORM, ident=request_id
            )
            if (
                row is None
                or row.consumed_at is not None
                or row.expires_at <= now
                or row.approval_attempts >= max_approval_attempts
            ):
                return False
            if pairing_code_hash is not None:
                pairing_row = await session.get(
                    entity=McpOAuthPairingCodeORM,
                    ident=pairing_code_hash,
                )
                if (
                    pairing_row is None
                    or pairing_row.consumed_at is not None
                    or pairing_row.expires_at <= now
                ):
                    return False
                pairing_row.consumed_at = now
            row.consumed_at = now
            return True


def _authorization_request_record(
    row: McpOAuthAuthorizationRequestORM,
) -> LocalOAuthAuthorizationRequestRecord:
    """Map an authorization request row to its immutable record.

    Args:
        row: Persisted authorization request ORM row.

    Returns:
        Immutable authorization request record.
    """
    return LocalOAuthAuthorizationRequestRecord(
        request_id=row.request_id,
        client_id=row.client_id,
        client_name=row.client_name,
        state=row.state,
        scopes=tuple(row.scopes),
        code_challenge=row.code_challenge,
        redirect_uri=row.redirect_uri,
        redirect_uri_provided_explicitly=row.redirect_uri_provided_explicitly,
        resource=row.resource,
        expires_at=row.expires_at,
        approval_attempts=row.approval_attempts,
        consumed_at=row.consumed_at,
    )
