"""Local operator approval and client-connection administration for MCP OAuth."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from http import HTTPStatus

from mcp.server.auth.provider import (
    construct_redirect_uri,
)

from app.mcp_server.local_oauth.contracts import (
    LocalMcpOAuthSettings,
    LocalOAuthAuthorizationRequestRecord,
    LocalOAuthPairingCode,
)
from app.mcp_server.local_oauth.persistence.local_oauth_authorization_repository import (
    LocalOAuthAuthorizationRepository,
)


@dataclass(frozen=True, slots=True)
class LocalOAuthApprovalError(Exception):
    """Safe approval failure without exposing operator credentials."""

    status_code: int
    detail: str

    def __post_init__(self) -> None:
        """Initialize base exception arguments for both constructor forms."""
        Exception.__init__(self, self.status_code, self.detail)


class LocalMcpOAuthApprovalService:
    """Own browser approval and single-use pairing-code transitions."""

    def __init__(
        self,
        authorizations: LocalOAuthAuthorizationRepository,
        settings: LocalMcpOAuthSettings,
    ) -> None:
        """Initialize approval state dependencies.

        Args:
            authorizations: Durable local approval request store.
            settings: Local approval and token lifetime policy.
        """
        self._authorizations = authorizations
        self._settings = settings

    async def pending_authorization(
        self,
        request_id: str,
    ) -> LocalOAuthAuthorizationRequestRecord:
        """Return one valid approval request for the local browser screen.

        Args:
            request_id: Value supplied to pending_authorization.
        Returns:
            LocalOAuthAuthorizationRequestRecord: Value produced by pending_authorization."""
        record = await self._authorizations.get_authorization_request(
            request_id=request_id
        )
        now = current_epoch_seconds()
        if record is None or record.consumed_at is not None or record.expires_at <= now:
            raise LocalOAuthApprovalError(
                status_code=HTTPStatus.BAD_REQUEST,
                detail="OAuth approval request is invalid or expired",
            )
        if record.approval_attempts >= self._settings.max_approval_attempts:
            raise LocalOAuthApprovalError(
                status_code=HTTPStatus.TOO_MANY_REQUESTS,
                detail="OAuth approval request is locked",
            )
        return record

    async def create_pairing_code(self) -> LocalOAuthPairingCode:
        """Create one short-lived code without exposing OAuth bearer tokens.

        Returns:
            Newly generated single-use pairing code and expiry epoch.
        """
        code = _pairing_code()
        now = current_epoch_seconds()
        expires_at = now + self._settings.pairing_code_ttl_seconds
        await self._authorizations.create_pairing_code(
            code_hash=hash_opaque_value(code),
            expires_at=expires_at,
            now=now,
        )
        return LocalOAuthPairingCode(code=code, expires_at=expires_at)

    async def approve_authorization(
        self,
        request_id: str,
        approval_code: str,
    ) -> str:
        """Approve one request with a single-use code or bootstrap operator key.

        Args:
            request_id: Value supplied to approve_authorization.
            approval_code: One-time pairing code or bootstrap operator key.
        Returns:
            str: Value produced by approve_authorization."""
        record = await self.pending_authorization(request_id)
        pairing_code_hash = self._pairing_code_hash(approval_code)
        code = new_opaque_value()
        now = current_epoch_seconds()
        issued = await self._authorizations.approve_authorization_request(
            request_id=request_id,
            code=code,
            code_hash=hash_opaque_value(code),
            code_expires_at=now + self._settings.authorization_code_ttl_seconds,
            now=now,
            max_approval_attempts=self._settings.max_approval_attempts,
            pairing_code_hash=pairing_code_hash,
        )
        if issued is None:
            await self._raise_failed_approval(request_id)
        return construct_redirect_uri(
            redirect_uri_base=record.redirect_uri,
            code=code,
            state=record.state,
        )

    async def deny_authorization(
        self,
        request_id: str,
        approval_code: str,
    ) -> str:
        """Deny one request with a single-use code or bootstrap operator key.

        Args:
            request_id: Value supplied to deny_authorization.
            approval_code: One-time pairing code or bootstrap operator key.
        Returns:
            str: Value produced by deny_authorization."""
        record = await self.pending_authorization(request_id)
        denied = await self._authorizations.deny_authorization_request(
            request_id=request_id,
            now=current_epoch_seconds(),
            max_approval_attempts=self._settings.max_approval_attempts,
            pairing_code_hash=self._pairing_code_hash(approval_code),
        )
        if not denied:
            await self._raise_failed_approval(request_id)
        return construct_redirect_uri(
            redirect_uri_base=record.redirect_uri,
            error="access_denied",
            error_description="Local operator denied MCP access",
            state=record.state,
        )

    def _pairing_code_hash(self, approval_code: str) -> str | None:
        """Execute pairing code hash.

        Args:
            approval_code: Approval code used by this operation.

        Returns:
            str | None result produced by pairing code hash.
        """
        if hmac.compare_digest(
            approval_code.encode("utf-8"),
            self._settings.approval_key.encode("utf-8"),
        ):
            return None
        return hash_opaque_value(_normalize_pairing_code(approval_code))

    async def _raise_failed_approval(self, request_id: str) -> None:
        """Execute raise failed approval.

        Args:
            request_id: Identifier for request.
        """
        attempts = await self._authorizations.record_failed_approval(
            request_id=request_id,
            now=current_epoch_seconds(),
            max_approval_attempts=self._settings.max_approval_attempts,
        )
        if attempts == 0:
            raise LocalOAuthApprovalError(
                status_code=HTTPStatus.BAD_REQUEST,
                detail="OAuth approval request is no longer available",
            )
        if attempts >= self._settings.max_approval_attempts:
            raise LocalOAuthApprovalError(
                status_code=HTTPStatus.TOO_MANY_REQUESTS,
                detail="OAuth approval request is locked",
            )
        raise LocalOAuthApprovalError(
            status_code=HTTPStatus.FORBIDDEN,
            detail="OAuth pairing code is invalid",
        )


def new_opaque_value() -> str:
    """Create a new opaque approval value.

    Returns:
        New opaque approval value.
    """
    return secrets.token_urlsafe(32)


def _pairing_code() -> str:
    """Execute pairing code.

    Returns:
        str result produced by pairing code.
    """
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    compact = "".join(secrets.choice(alphabet) for _ in range(8))
    return f"{compact[:4]}-{compact[4:]}"


def _normalize_pairing_code(value: str) -> str:
    """Normalize pairing code.

    Args:
        value: Value being processed.

    Returns:
        Normalized pairing code.
    """
    compact = "".join(character for character in value.upper() if character.isalnum())
    if len(compact) != 8:
        return compact
    return f"{compact[:4]}-{compact[4:]}"


def hash_opaque_value(value: str) -> str:
    """Hash an opaque approval value.

    Args:
        value: Value to transform.

    Returns:
        Stable hash of the opaque approval value.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def current_epoch_seconds() -> int:
    """Return the current Unix epoch time in seconds.

    Returns:
        Current Unix epoch time in seconds.
    """
    return int(time.time())
