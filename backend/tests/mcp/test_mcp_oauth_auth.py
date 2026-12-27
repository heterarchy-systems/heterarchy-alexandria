"""MCP OAuth authentication behavior tests."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta

import anyio
import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from starlette.requests import Request
from tests.config_test_data import mcp_config_values

from app.mcp_server.http_auth_gate import BearerJwtMcpHttpAuthGate
from app.mcp_server.oauth_bearer_verifier import (
    OAuthBearerTokenError,
    OAuthBearerTokenVerifier,
    OAuthBearerVerifierConfig,
)
from app.mcp_server.protected_resource_metadata import protected_resource_metadata
from app.platform.config.mcp_config import McpConfig
from app.shared.serialization.orjson_codec import dumps_json


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _jwk_int(value: int) -> str:
    byte_length = (value.bit_length() + 7) // 8
    return _base64url(value.to_bytes(byte_length, "big"))


def _signed_jwt(
    private_key: rsa.RSAPrivateKey,
    claims: dict[str, object],
    kid: str = "test-key",
) -> str:
    header = {"alg": "RS256", "kid": kid}
    signing_input = b".".join(
        [
            _base64url(dumps_json(header)).encode("ascii"),
            _base64url(dumps_json(claims)).encode("ascii"),
        ]
    )
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input.decode('ascii')}.{_base64url(signature)}"


def _jwks(private_key: rsa.RSAPrivateKey, kid: str = "test-key") -> dict[str, object]:
    public_numbers = private_key.public_key().public_numbers()
    return {
        "keys": [
            {
                "kty": "RSA",
                "kid": kid,
                "alg": "RS256",
                "n": _jwk_int(public_numbers.n),
                "e": _jwk_int(public_numbers.e),
            }
        ]
    }


def test_oauth_bearer_verifier_accepts_jwks_signed_rs256_token() -> None:
    """OAuth verifier should validate issuer, audience, expiry, and scopes."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    async def jwks_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_jwks(private_key))

    now = datetime.now(UTC)
    token = _signed_jwt(
        private_key,
        {
            "iss": "https://auth.example.com",
            "aud": "https://mcp.example.com/mcp",
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "nbf": int((now - timedelta(minutes=1)).timestamp()),
            "scope": "alexandria:mcp alexandria:read",
        },
    )
    verifier = OAuthBearerTokenVerifier(
        OAuthBearerVerifierConfig(
            issuer="https://auth.example.com",
            audience="https://mcp.example.com/mcp",
            jwks_url="https://auth.example.com/.well-known/jwks.json",
            required_scopes=("alexandria:mcp",),
        ),
        transport=httpx.MockTransport(jwks_transport),
    )

    async def verify_token() -> str:
        claims = await verifier.verify(token)
        return claims.iss

    assert anyio.run(verify_token) == "https://auth.example.com"


@pytest.mark.parametrize(
    ("changed_claims", "forged", "reason"),
    [
        ({}, True, "signature is invalid"),
        ({"exp": 1}, False, "is expired"),
        ({"iss": "https://evil.example.com"}, False, "issuer is invalid"),
        ({"aud": "https://other.example.com/mcp"}, False, "audience is invalid"),
        ({"nbf": 4_102_444_800}, False, "is not active yet"),
        ({"scope": "alexandria:read"}, False, "scope is insufficient"),
    ],
)
def test_oauth_bearer_verifier_rejects_untrusted_token(
    changed_claims: dict[str, object], forged: bool, reason: str
) -> None:
    """Each trust condition of the external OAuth mode denies on its own."""
    issuer_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = _signed_jwt(
        attacker_key if forged else issuer_key,
        {
            "iss": "https://auth.example.com",
            "aud": "https://mcp.example.com/mcp",
            "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
            "scope": "alexandria:mcp",
            **changed_claims,
        },
    )
    verifier = OAuthBearerTokenVerifier(
        OAuthBearerVerifierConfig(
            issuer="https://auth.example.com",
            audience="https://mcp.example.com/mcp",
            jwks_url="https://auth.example.com/.well-known/jwks.json",
            required_scopes=("alexandria:mcp",),
        ),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=_jwks(issuer_key))
        ),
    )

    with pytest.raises(OAuthBearerTokenError, match=reason):
        anyio.run(verifier.verify, token)


def test_oauth_bearer_verifier_refetches_rotated_keys_once_per_interval() -> None:
    """A rotated key is accepted, and unknown key ids cannot flood the issuer."""
    old_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    new_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = 0.0
    fetches = 0
    responses = {
        1: httpx.Response(200, json=_jwks(old_key, "old")),
        2: httpx.Response(503),
        3: httpx.Response(200, json=_jwks(new_key, "new")),
    }

    async def jwks_transport(request: httpx.Request) -> httpx.Response:
        nonlocal fetches
        fetches += 1
        return responses[fetches]

    claims: dict[str, object] = {
        "iss": "https://auth.example.com",
        "aud": "https://mcp.example.com/mcp",
        "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
        "scope": "alexandria:mcp",
    }
    old_token = _signed_jwt(old_key, claims, "old")
    new_token = _signed_jwt(new_key, claims, "new")
    verifier = OAuthBearerTokenVerifier(
        OAuthBearerVerifierConfig(
            issuer="https://auth.example.com",
            audience="https://mcp.example.com/mcp",
            jwks_url="https://auth.example.com/.well-known/jwks.json",
            required_scopes=("alexandria:mcp",),
        ),
        transport=httpx.MockTransport(jwks_transport),
        clock=lambda: now,
    )

    async def scenario() -> None:
        nonlocal now
        await verifier.verify(old_token)
        with pytest.raises(OAuthBearerTokenError):
            await verifier.verify(new_token)
        assert fetches == 1

        now = 60.0
        with pytest.raises(OAuthBearerTokenError):
            await verifier.verify(new_token)
        await verifier.verify(old_token)
        assert fetches == 2

        now = 120.0
        async with asyncio.TaskGroup() as group:
            group.create_task(verifier.verify(new_token))
            group.create_task(verifier.verify(new_token))
        assert fetches == 3

    anyio.run(scenario)


def test_oauth_first_key_load_is_shared_and_its_failure_is_not_a_lockout() -> None:
    """An issuer that is down denies waiting requests once, then recovers at once."""
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    fetches = 0
    release_first_fetch = asyncio.Event()

    async def jwks_transport(request: httpx.Request) -> httpx.Response:
        nonlocal fetches
        fetches += 1
        if fetches == 1:
            await release_first_fetch.wait()
            raise httpx.ConnectError("issuer is down", request=request)
        return httpx.Response(200, json=_jwks(signing_key, "key-1"))

    token = _signed_jwt(
        signing_key,
        {
            "iss": "https://auth.example.com",
            "aud": "https://mcp.example.com/mcp",
            "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
            "scope": "alexandria:mcp",
        },
        "key-1",
    )
    verifier = OAuthBearerTokenVerifier(
        OAuthBearerVerifierConfig(
            issuer="https://auth.example.com",
            audience="https://mcp.example.com/mcp",
            jwks_url="https://auth.example.com/.well-known/jwks.json",
            required_scopes=("alexandria:mcp",),
        ),
        transport=httpx.MockTransport(jwks_transport),
        clock=lambda: 0.0,
    )

    async def scenario() -> None:
        waiting = [asyncio.create_task(verifier.verify(token)) for _ in range(3)]
        while fetches == 0:
            await asyncio.sleep(0)
        release_first_fetch.set()
        denied = await asyncio.gather(*waiting, return_exceptions=True)
        assert [type(result) for result in denied] == [OAuthBearerTokenError] * 3
        assert fetches == 1

        async with asyncio.TaskGroup() as group:
            for _ in range(3):
                group.create_task(verifier.verify(token))
        assert fetches == 2

    anyio.run(scenario)


def test_mcp_oauth_mode_challenges_missing_bearer_token() -> None:
    """OAuth MCP mode should use standard Bearer challenge, not custom headers."""
    scope = {
        "type": "http",
        "scheme": "https",
        "headers": [(b"host", b"mcp.example.com")],
    }
    verifier = OAuthBearerTokenVerifier(
        OAuthBearerVerifierConfig(
            issuer="https://auth.example.com",
            audience="https://mcp.example.com/mcp",
            jwks_url="https://auth.example.com/.well-known/jwks.json",
            required_scopes=("alexandria:mcp",),
        )
    )
    gate = BearerJwtMcpHttpAuthGate(verifier)

    result = anyio.run(gate.authorize, scope)

    assert result.allowed is False
    assert result.status_code == 401
    assert result.detail == "OAuth bearer token required"
    assert result.headers["WWW-Authenticate"].startswith("Bearer ")
    assert (
        'resource_metadata="https://mcp.example.com/.well-known'
        in result.headers["WWW-Authenticate"]
    )


def test_mcp_oauth_mode_rejects_non_ascii_bearer_token() -> None:
    """A token that is not ASCII is an invalid credential, not a server error."""
    scope = {
        "type": "http",
        "scheme": "https",
        "headers": [
            (b"host", b"mcp.example.com"),
            (b"authorization", "Bearer é.é.é".encode()),
        ],
    }
    gate = BearerJwtMcpHttpAuthGate(
        OAuthBearerTokenVerifier(
            OAuthBearerVerifierConfig(
                issuer="https://auth.example.com",
                audience="https://mcp.example.com/mcp",
                jwks_url="https://auth.example.com/.well-known/jwks.json",
                required_scopes=("alexandria:mcp",),
            )
        )
    )

    result = anyio.run(gate.authorize, scope)

    assert result.allowed is False
    assert result.status_code == 401


def test_mcp_protected_resource_metadata_uses_injected_oauth_config() -> None:
    """Protected-resource metadata should advertise configured OAuth servers."""
    request = Request(
        {
            "type": "http",
            "scheme": "https",
            "server": ("mcp.example.com", 443),
            "path": "/.well-known/oauth-protected-resource",
            "headers": [(b"host", b"mcp.example.com")],
        }
    )
    config = McpConfig(
        _env_file=None,
        **mcp_config_values(
            mcp_auth_mode="oauth2",
            mcp_oauth_issuer="https://auth.example.com",
            mcp_oauth_audience="https://mcp.example.com/mcp",
            mcp_oauth_jwks_url="https://auth.example.com/.well-known/jwks.json",
            mcp_oauth_resource="https://mcp.example.com/mcp",
        ),
    )

    assert protected_resource_metadata(request, config) == {
        "resource": "https://mcp.example.com/mcp",
        "authorization_servers": ["https://auth.example.com"],
        "scopes_supported": ["alexandria:mcp"],
        "bearer_methods_supported": ["header"],
        "resource_documentation": (
            "heterarchy-alexandria MCP server for memory, vault, graph, and "
            "operations tools."
        ),
    }
