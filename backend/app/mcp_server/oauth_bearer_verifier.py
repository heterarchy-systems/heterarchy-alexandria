"""OAuth Bearer JWT verification for the ChatGPT-facing MCP endpoint."""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import ValidationError

from app.mcp_server.type_validate.oauth.oauth_jwt_schemas import (
    JsonWebKeySetPayload,
    JwtClaimsPayload,
    JwtHeaderPayload,
    RsaJsonWebKeyPayload,
)

_JWKS_REFETCH_INTERVAL_SECONDS: Final[float] = 60.0


class OAuthBearerTokenError(Exception):
    """Raised when an MCP OAuth bearer token is missing, invalid, or insufficient."""


@dataclass(frozen=True)
class OAuthBearerVerifierConfig:
    """Configuration needed to verify MCP OAuth Bearer JWTs."""

    issuer: str
    audience: str
    jwks_url: str
    required_scopes: tuple[str, ...]


class OAuthBearerTokenVerifier:
    """Verify RS256 OAuth Bearer JWTs against a configured JWKS endpoint."""

    def __init__(
        self,
        config: OAuthBearerVerifierConfig,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._transport = transport
        self._clock = clock
        self._jwks: JsonWebKeySetPayload | None = None
        self._refetch_allowed_at = 0.0
        self._failed_fetches = 0
        self._fetch_lock = asyncio.Lock()

    async def verify(self, token: str) -> JwtClaimsPayload:
        """Verify a bearer token and return validated claims.

        Raises:
            OAuthBearerTokenError: If the token cannot be trusted.
        """
        header, claims, signing_input, signature = _decode_unsigned_token(token)
        key = await self._public_key(header)
        try:
            key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature as exc:
            raise OAuthBearerTokenError("Bearer token signature is invalid") from exc
        self._validate_claims(claims)
        return claims

    async def _fetch_jwks(self) -> JsonWebKeySetPayload:
        self._refetch_allowed_at = self._clock() + _JWKS_REFETCH_INTERVAL_SECONDS
        async with httpx.AsyncClient(transport=self._transport, timeout=10.0) as client:
            response = await client.get(self._config.jwks_url)
            response.raise_for_status()
        try:
            payload = JsonWebKeySetPayload.model_validate_json(response.content)
        except ValidationError as exc:
            raise OAuthBearerTokenError("JWKS payload is invalid") from exc
        self._jwks = payload
        return payload

    async def _public_key(self, header: JwtHeaderPayload) -> rsa.RSAPublicKey:
        """Select the signing key, refetching rotated keys at most once per interval.

        Raises:
            OAuthBearerTokenError: If no current key matches the token key id.
        """
        key = _key_by_id(self._jwks, header)
        if key is None:
            key = _key_by_id(await self._refreshed_jwks(), header)
        if key is None:
            raise OAuthBearerTokenError("Bearer token key id is unknown")
        return _rsa_public_key(key)

    async def _refreshed_jwks(self) -> JsonWebKeySetPayload:
        """Load the first key set, or refetch it once the interval has passed.

        Requests that wait for the same first load share its outcome. The interval
        starts to apply only after a key set was loaded.

        Raises:
            OAuthBearerTokenError: If the key set cannot be fetched.
        """
        failed_fetches = self._failed_fetches
        async with self._fetch_lock:
            if self._jwks is None:
                if failed_fetches != self._failed_fetches:
                    raise OAuthBearerTokenError("JWKS could not be fetched")
            elif self._clock() < self._refetch_allowed_at:
                return self._jwks
            try:
                return await self._fetch_jwks()
            except (httpx.HTTPError, OAuthBearerTokenError) as exc:
                self._failed_fetches += 1
                raise OAuthBearerTokenError("JWKS could not be fetched") from exc

    def _validate_claims(self, claims: JwtClaimsPayload) -> None:
        now = int(datetime.now(UTC).timestamp())
        if claims.iss != self._config.issuer:
            raise OAuthBearerTokenError("Bearer token issuer is invalid")
        if not _audience_matches(claims.aud, self._config.audience):
            raise OAuthBearerTokenError("Bearer token audience is invalid")
        if claims.exp <= now:
            raise OAuthBearerTokenError("Bearer token is expired")
        if claims.nbf is not None and claims.nbf > now:
            raise OAuthBearerTokenError("Bearer token is not active yet")
        missing = set(self._config.required_scopes) - set(_claim_scopes(claims))
        if missing:
            raise OAuthBearerTokenError("Bearer token scope is insufficient")


def _key_by_id(
    jwks: JsonWebKeySetPayload | None, header: JwtHeaderPayload
) -> RsaJsonWebKeyPayload | None:
    if jwks is None:
        return None
    return next((key for key in jwks.keys if key.kid == header.kid), None)


def _decode_unsigned_token(
    token: str,
) -> tuple[JwtHeaderPayload, JwtClaimsPayload, bytes, bytes]:
    segments = token.split(".")
    if len(segments) != 3:
        raise OAuthBearerTokenError("Bearer token is not a JWT")
    header_segment, claim_segment, signature_segment = segments
    try:
        signing_input = f"{header_segment}.{claim_segment}".encode("ascii")
        header = JwtHeaderPayload.model_validate_json(_decode_base64url(header_segment))
        claims = JwtClaimsPayload.model_validate_json(_decode_base64url(claim_segment))
        signature = _decode_base64url(signature_segment)
    except (UnicodeEncodeError, ValidationError, ValueError) as exc:
        raise OAuthBearerTokenError("Bearer token payload is invalid") from exc
    return header, claims, signing_input, signature


def _decode_base64url(value: str) -> bytes:
    padding_length = (-len(value)) % 4
    padded = value + ("=" * padding_length)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _rsa_public_key(key: RsaJsonWebKeyPayload) -> rsa.RSAPublicKey:
    public_numbers = rsa.RSAPublicNumbers(
        e=int.from_bytes(_decode_base64url(key.e), "big"),
        n=int.from_bytes(_decode_base64url(key.n), "big"),
    )
    return public_numbers.public_key()


def _audience_matches(aud: str | tuple[str, ...], expected: str) -> bool:
    if isinstance(aud, str):
        return aud == expected
    return expected in aud


def _claim_scopes(claims: JwtClaimsPayload) -> Sequence[str]:
    if claims.scp is not None:
        return claims.scp
    if claims.scope is not None:
        return tuple(scope for scope in claims.scope.split(" ") if scope)
    return ()
