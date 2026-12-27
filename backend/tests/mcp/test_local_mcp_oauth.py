"""End-to-end tests for Alexandria's self-hosted MCP OAuth server."""

from __future__ import annotations

import base64
import hashlib
import inspect
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.server.auth.provider import (
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl
from sqlalchemy import select
from tests.config_test_data import mcp_config_values

from app.mcp_server.backend_api_client import AlexandriaApiClient
from app.mcp_server.local_oauth.contracts import (
    LocalMcpOAuthSettings,
    LocalOAuthAuthorizationRequestRecord,
    PairingCodeHashProof,
)
from app.mcp_server.local_oauth.local_oauth_enums import (
    LocalOAuthClientConnectionStatus,
    LocalOAuthTokenKind,
)
from app.mcp_server.local_oauth.orm import (
    McpOAuthAuthorizationORM,
    McpOAuthClientORM,
    McpOAuthPairingCodeORM,
    McpOAuthTokenORM,
)
from app.mcp_server.local_oauth.provider import LocalMcpOAuthProvider
from app.mcp_server.local_oauth.provider_approval import LocalOAuthApprovalError
from app.mcp_server.local_oauth.repository import create_local_mcp_oauth_repositories
from app.mcp_server.local_oauth.runtime import (
    LocalMcpOAuthRuntime,
    build_local_mcp_oauth_runtime,
)
from app.mcp_server.server_runtime import build_mcp_server, mcp_transport_security
from app.mcp_server.tools.mcp_backend_gateway import HttpMcpBackendGateway
from app.mcp_server.type_validate.oauth.config_contracts import (
    LocalOAuth2Settings,
    McpApiConfig,
)
from app.platform.config.mcp_config import McpConfig
from app.shared.infrastructure.database import Database
from app.shared.security.secret_cipher import SecretCipher

ISSUER = "http://localhost"
RESOURCE = "http://localhost/mcp"
APPROVAL_KEY = "local-approval-key-with-32-characters"
VERIFIER = "mcp-pkce-verifier-with-enough-entropy-0123456789"
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode("utf-8")).digest())
    .decode("ascii")
    .rstrip("=")
)


def _settings() -> LocalMcpOAuthSettings:
    return LocalMcpOAuthSettings(
        issuer_url=ISSUER,
        resource_url=RESOURCE,
        required_scopes=("alexandria:mcp",),
        default_scopes=("alexandria:mcp", "offline_access"),
        access_token_ttl_seconds=3600,
        refresh_token_ttl_seconds=86400,
        authorization_code_ttl_seconds=300,
        approval_ttl_seconds=600,
        pairing_code_ttl_seconds=300,
        max_approval_attempts=3,
        approval_key=APPROVAL_KEY,
    )


def _client() -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        redirect_uris=[AnyUrl("https://chatgpt.com/oauth/callback")],
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        scope="alexandria:mcp offline_access",
        client_name="ChatGPT",
        client_id="client-1",
        client_secret=None,
        client_id_issued_at=1,
        client_secret_expires_at=None,
    )


async def _provider(tmp_path: Path) -> tuple[Database, LocalMcpOAuthRuntime]:
    database = Database(
        database_url=os.environ["DATABASE_URL"],
    )
    settings = _settings()
    config = McpConfig(
        _env_file=None,
        **mcp_config_values(
            mcp_auth_mode="local_oauth2",
            mcp_oauth_issuer=settings.issuer_url,
            mcp_oauth_resource=settings.resource_url,
            mcp_oauth_required_scope=" ".join(settings.required_scopes),
            mcp_local_approval_key=settings.approval_key,
            mcp_local_access_token_ttl_seconds=settings.access_token_ttl_seconds,
            mcp_local_refresh_token_ttl_seconds=settings.refresh_token_ttl_seconds,
            mcp_local_authorization_code_ttl_seconds=settings.authorization_code_ttl_seconds,
            mcp_local_approval_ttl_seconds=settings.approval_ttl_seconds,
            mcp_local_pairing_code_ttl_seconds=settings.pairing_code_ttl_seconds,
            mcp_local_max_approval_attempts=settings.max_approval_attempts,
        ),
    )
    auth_settings = config.auth_settings()
    assert isinstance(auth_settings, LocalOAuth2Settings)
    runtime = build_local_mcp_oauth_runtime(
        config=auth_settings,
        database=database,
        secret_cipher=SecretCipher(key=b"x" * 32),
    )
    return database, runtime


def test_local_oauth_provider_sdk_callback_contract() -> None:
    """Pin the user-approved SDK callback surface and callable signatures."""
    expected_callbacks = {
        "get_client",
        "register_client",
        "authorize",
        "load_authorization_code",
        "exchange_authorization_code",
        "load_refresh_token",
        "exchange_refresh_token",
        "load_access_token",
        "revoke_token",
    }
    own_methods = {
        name
        for name, member in vars(LocalMcpOAuthProvider).items()
        if not (name.startswith("__") and name.endswith("__"))
        and (
            inspect.isfunction(member) or isinstance(member, staticmethod | classmethod)
        )
    }
    assert own_methods == expected_callbacks
    for name in sorted(expected_callbacks):
        callback = vars(LocalMcpOAuthProvider)[name]
        sdk_callback = vars(OAuthAuthorizationServerProvider)[name]
        assert inspect.isfunction(callback), name
        assert inspect.iscoroutinefunction(callback), name
        assert vars(callback).get("__override__") is True, name
        actual_parameters = tuple(
            (parameter.name, parameter.kind, parameter.default)
            for parameter in inspect.signature(callback).parameters.values()
        )
        sdk_parameters = tuple(
            (parameter.name, parameter.kind, parameter.default)
            for parameter in inspect.signature(sdk_callback).parameters.values()
        )
        assert actual_parameters == sdk_parameters, name
    assert "exchange_identity_assertion" not in vars(LocalMcpOAuthProvider)
    assert (
        LocalMcpOAuthProvider.exchange_identity_assertion
        is OAuthAuthorizationServerProvider.exchange_identity_assertion
    )


def test_local_oauth_provider_issues_rotates_and_revokes_hashed_tokens(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        database, runtime = await _provider(tmp_path)
        provider = runtime.provider
        client = _client()
        client.client_secret = "dynamic-client-secret"
        try:
            await provider.register_client(client)
            restored = await provider.get_client("client-1")
            assert restored is not None
            assert restored.client_secret == "dynamic-client-secret"

            approval_url = await provider.authorize(
                client,
                AuthorizationParams(
                    state="state-1",
                    scopes=["alexandria:mcp", "offline_access"],
                    code_challenge=CHALLENGE,
                    redirect_uri=AnyUrl("https://chatgpt.com/oauth/callback"),
                    redirect_uri_provided_explicitly=True,
                    resource=RESOURCE,
                ),
            )
            request_id = parse_qs(urlparse(approval_url).query)["request_id"][0]
            with pytest.raises(LocalOAuthApprovalError, match="invalid"):
                await runtime.approval_service.approve_authorization(
                    request_id=request_id,
                    approval_code="wrong-key",
                )

            pairing = await runtime.approval_service.create_pairing_code()
            redirect_url = await runtime.approval_service.approve_authorization(
                request_id=request_id,
                approval_code=pairing.code,
            )
            redirect_query = parse_qs(urlparse(redirect_url).query)
            code = redirect_query["code"][0]
            assert redirect_query["state"] == ["state-1"]

            second_approval_url = await provider.authorize(
                client,
                AuthorizationParams(
                    state="state-2",
                    scopes=["alexandria:mcp", "offline_access"],
                    code_challenge=CHALLENGE,
                    redirect_uri=AnyUrl("https://chatgpt.com/oauth/callback"),
                    redirect_uri_provided_explicitly=True,
                    resource=RESOURCE,
                ),
            )
            second_request_id = parse_qs(urlparse(second_approval_url).query)[
                "request_id"
            ][0]
            with pytest.raises(LocalOAuthApprovalError, match="invalid"):
                await runtime.approval_service.approve_authorization(
                    request_id=second_request_id,
                    approval_code=pairing.code,
                )

            authorization_code = await provider.load_authorization_code(client, code)
            assert authorization_code is not None
            first_pair = await provider.exchange_authorization_code(
                client,
                authorization_code,
            )
            with pytest.raises(TokenError, match="unavailable"):
                await provider.exchange_authorization_code(client, authorization_code)

            first_access = first_pair.access_token
            first_refresh = first_pair.refresh_token
            assert first_refresh is not None
            assert await provider.load_access_token(first_access) is not None
            loaded_refresh = await provider.load_refresh_token(client, first_refresh)
            assert loaded_refresh is not None

            second_pair = await provider.exchange_refresh_token(
                client,
                loaded_refresh,
                ["alexandria:mcp", "offline_access"],
            )
            assert await provider.load_access_token(first_access) is None
            assert await provider.load_refresh_token(client, first_refresh) is None
            assert (
                await provider.load_access_token(second_pair.access_token) is not None
            )
            second_refresh = second_pair.refresh_token
            assert second_refresh is not None
            loaded_second_refresh = await provider.load_refresh_token(
                client,
                second_refresh,
            )
            assert loaded_second_refresh is not None
            connections = await runtime.connections_service.list_client_connections()
            assert len(connections) == 1
            connected = connections[0]
            assert connected.client_id == "client-1"
            assert connected.client_name == "ChatGPT"
            assert connected.status is LocalOAuthClientConnectionStatus.CONNECTED
            assert connected.connected is True
            assert connected.refresh_token_expires_at is not None
            extended = await runtime.connections_service.extend_client_connection(
                "client-1"
            )
            assert extended is not None
            assert extended.refresh_token_expires_at is not None
            assert (
                extended.refresh_token_expires_at
                == connected.refresh_token_expires_at
                + _settings().refresh_token_ttl_seconds
            )

            async with database.session() as session:
                client_row = await session.get(McpOAuthClientORM, "client-1")
                authorization_rows = tuple(
                    (await session.execute(select(McpOAuthAuthorizationORM)))
                    .scalars()
                    .all()
                )
                token_rows = tuple(
                    (await session.execute(select(McpOAuthTokenORM))).scalars().all()
                )
                pairing_rows = tuple(
                    (await session.execute(select(McpOAuthPairingCodeORM)))
                    .scalars()
                    .all()
                )
            assert client_row is not None
            assert client_row.client_secret_ciphertext != "dynamic-client-secret"
            assert all(row.code_hash != code for row in authorization_rows)
            raw_tokens = {
                first_access,
                first_refresh,
                second_pair.access_token,
                second_refresh,
            }
            assert raw_tokens.isdisjoint(row.token_hash for row in token_rows)
            assert len(pairing_rows) == 1
            assert pairing_rows[0].code_hash != pairing.code
            assert pairing_rows[0].consumed_at is not None

            await provider.revoke_token(loaded_second_refresh)
            assert await provider.load_access_token(second_pair.access_token) is None
            revoked_connections = (
                await runtime.connections_service.list_client_connections()
            )
            assert len(revoked_connections) == 1
            assert (
                revoked_connections[0].status
                is LocalOAuthClientConnectionStatus.REGISTERED
            )

            deleted = await runtime.connections_service.delete_client_connection(
                "client-1"
            )
            assert deleted is True
            assert await provider.load_access_token(second_pair.access_token) is None
            assert await provider.get_client("client-1") is None
            assert await runtime.connections_service.list_client_connections() == ()

            async with database.session() as session:
                client_row = await session.get(McpOAuthClientORM, "client-1")
                authorization_rows = tuple(
                    (await session.execute(select(McpOAuthAuthorizationORM)))
                    .scalars()
                    .all()
                )
                token_rows = tuple(
                    (await session.execute(select(McpOAuthTokenORM))).scalars().all()
                )
            assert client_row is None
            assert authorization_rows == ()
            assert token_rows == ()
        finally:
            await database.shutdown()

    anyio.run(scenario)


def test_local_oauth_http_flow_enforces_pkce_and_bearer_auth(tmp_path: Path) -> None:
    async def setup() -> tuple[Database, LocalMcpOAuthRuntime]:
        return await _provider(tmp_path)

    database, runtime = anyio.run(setup)
    backend_client = AlexandriaApiClient(
        McpApiConfig(base_url="http://backend:8000", timeout=5.0),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )
    server = build_mcp_server(
        gateway=HttpMcpBackendGateway(backend_client),
        local_oauth_runtime=runtime,
    )
    mcp_app = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        host="localhost",
        transport_security=mcp_transport_security("localhost"),
    )
    try:
        with TestClient(mcp_app, base_url=ISSUER) as client:
            registration = client.post(
                "/register",
                json={
                    "redirect_uris": ["https://chatgpt.com/oauth/callback"],
                    "token_endpoint_auth_method": "none",
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "scope": "alexandria:mcp offline_access",
                    "client_name": "ChatGPT",
                },
            )
            assert registration.status_code == 201
            client_id = registration.json()["client_id"]

            authorization = client.get(
                "/authorize",
                params={
                    "response_type": "code",
                    "client_id": client_id,
                    "redirect_uri": "https://chatgpt.com/oauth/callback",
                    "scope": "alexandria:mcp offline_access",
                    "state": "state-http",
                    "code_challenge": CHALLENGE,
                    "code_challenge_method": "S256",
                    "resource": RESOURCE,
                },
                follow_redirects=False,
            )
            assert authorization.status_code == 302
            approval_location = authorization.headers["location"]
            request_id = parse_qs(urlparse(approval_location).query)["request_id"][0]
            approval_page = client.get(approval_location)
            assert approval_page.status_code == 200
            assert APPROVAL_KEY not in approval_page.text
            assert 'name="pairing_code"' in approval_page.text
            assert "form-action" not in approval_page.headers["content-security-policy"]
            # Pooled connections belong to the loop that serves the client.
            assert client.portal is not None
            pairing = client.portal.call(runtime.approval_service.create_pairing_code)

            approval = client.post(
                "/approve",
                data={
                    "request_id": request_id,
                    "pairing_code": pairing.code,
                    "decision": "approve",
                },
                follow_redirects=False,
            )
            assert approval.status_code == 302
            assert approval.headers["location"].startswith(
                "https://chatgpt.com/oauth/callback?"
            )
            assert "content-security-policy" not in approval.headers
            code = parse_qs(urlparse(approval.headers["location"]).query)["code"][0]

            async def pairing_was_consumed() -> bool:
                async with database.session() as session:
                    rows = tuple(
                        (await session.execute(select(McpOAuthPairingCodeORM)))
                        .scalars()
                        .all()
                    )
                return len(rows) == 1 and rows[0].consumed_at is not None

            assert client.portal.call(pairing_was_consumed) is True

            bad_token = client.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": "https://chatgpt.com/oauth/callback",
                    "client_id": client_id,
                    "code_verifier": "wrong-verifier",
                    "resource": RESOURCE,
                },
            )
            assert bad_token.status_code == 400
            assert bad_token.json()["error"] == "invalid_grant"

            token = client.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": "https://chatgpt.com/oauth/callback",
                    "client_id": client_id,
                    "code_verifier": VERIFIER,
                    "resource": RESOURCE,
                },
            )
            assert token.status_code == 200
            token_payload = token.json()
            assert token_payload["refresh_token"]

            unauthenticated = client.post("/mcp", json={})
            assert unauthenticated.status_code == 401
            authenticated = client.post(
                "/mcp",
                json={},
                headers={"Authorization": f"Bearer {token_payload['access_token']}"},
            )
            assert authenticated.status_code != 401

            refreshed = client.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": token_payload["refresh_token"],
                    "client_id": client_id,
                    "scope": "alexandria:mcp offline_access",
                    "resource": RESOURCE,
                },
            )
            assert refreshed.status_code == 200
            assert refreshed.json()["access_token"] != token_payload["access_token"]
    finally:
        anyio.run(database.shutdown)


def test_local_oauth_write_flows_prune_expired_consumed_and_revoked_state() -> None:
    """OAuth writes deterministically prune stale rows while keeping EXPIRED status."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        now = 2_000_000
        try:
            repositories = create_local_mcp_oauth_repositories(
                session_factory=database.session_factory()
            )
            await repositories.clients.save_client(
                client_id="gc-client",
                client_secret_ciphertext=None,
                metadata={"client_name": "GC Client"},
                issued_at=now - 1000,
                secret_expires_at=None,
            )
            await repositories.clients.save_client(
                client_id="expired-client",
                client_secret_ciphertext=None,
                metadata={"client_name": "Expired Client"},
                issued_at=now - 1000,
                secret_expires_at=None,
            )

            # Seed expired authorization request, expired issued code, consumed & expired pairing codes,
            # expired access token, prior revoked token, and two expired refresh tokens on expired-client.
            async with database.session_factory()() as session, session.begin():
                session.add_all(
                    (
                        McpOAuthAuthorizationORM(
                            request_id="expired-pending",
                            client_id="gc-client",
                            client_name="GC Client",
                            state=None,
                            scopes=["alexandria:mcp"],
                            code_challenge=CHALLENGE,
                            redirect_uri="https://chatgpt.com/oauth/callback",
                            redirect_uri_provided_explicitly=True,
                            resource=RESOURCE,
                            expires_at=now - 10,
                            approval_attempts=0,
                            code_hash=None,
                        ),
                        McpOAuthAuthorizationORM(
                            request_id="expired-code",
                            client_id="gc-client",
                            client_name="GC Client",
                            state=None,
                            scopes=["alexandria:mcp"],
                            code_challenge=CHALLENGE,
                            redirect_uri="https://chatgpt.com/oauth/callback",
                            redirect_uri_provided_explicitly=True,
                            resource=RESOURCE,
                            expires_at=now,
                            approval_attempts=0,
                            code_hash="expired-code-hash",
                        ),
                        McpOAuthPairingCodeORM(
                            code_hash="consumed-pairing-hash",
                            expires_at=now + 300,
                            consumed_at=now - 5,
                            created_at=now - 10,
                        ),
                        McpOAuthPairingCodeORM(
                            code_hash="expired-pairing-hash",
                            expires_at=now - 1,
                            consumed_at=None,
                            created_at=now - 20,
                        ),
                        McpOAuthTokenORM(
                            token_hash="expired-access-hash",
                            token_kind=LocalOAuthTokenKind.ACCESS.value,
                            family_id="fam-old",
                            client_id="gc-client",
                            scopes=["alexandria:mcp"],
                            resource=RESOURCE,
                            expires_at=now - 1,
                            revoked_at=None,
                            created_at=now - 100,
                        ),
                        McpOAuthTokenORM(
                            token_hash="revoked-refresh-hash",
                            token_kind=LocalOAuthTokenKind.REFRESH.value,
                            family_id="fam-revoked",
                            client_id="gc-client",
                            scopes=["alexandria:mcp"],
                            resource=RESOURCE,
                            expires_at=now + 1000,
                            revoked_at=now - 1,
                            created_at=now - 100,
                        ),
                        McpOAuthTokenORM(
                            token_hash="expired-refresh-older",
                            token_kind=LocalOAuthTokenKind.REFRESH.value,
                            family_id="fam-exp-1",
                            client_id="expired-client",
                            scopes=["alexandria:mcp"],
                            resource=RESOURCE,
                            expires_at=now - 50,
                            revoked_at=None,
                            created_at=now - 200,
                        ),
                        McpOAuthTokenORM(
                            token_hash="expired-refresh-latest",
                            token_kind=LocalOAuthTokenKind.REFRESH.value,
                            family_id="fam-exp-2",
                            client_id="expired-client",
                            scopes=["alexandria:mcp"],
                            resource=RESOURCE,
                            expires_at=now - 10,
                            revoked_at=None,
                            created_at=now - 100,
                        ),
                    )
                )

            # Creating a new pairing code removes all prior expired/consumed pairing codes and expired authorizations.
            fresh_pairing_hash = hashlib.sha256(b"fresh-pairing").hexdigest()
            await repositories.authorizations.create_pairing_code(
                code_hash=fresh_pairing_hash,
                expires_at=now + 300,
                now=now,
            )
            await repositories.authorizations.create_authorization_request(
                record=LocalOAuthAuthorizationRequestRecord(
                    request_id="active-req",
                    client_id="gc-client",
                    client_name="GC Client",
                    state="s1",
                    scopes=("alexandria:mcp",),
                    code_challenge=CHALLENGE,
                    redirect_uri="https://chatgpt.com/oauth/callback",
                    redirect_uri_provided_explicitly=True,
                    resource=RESOURCE,
                    expires_at=now + 300,
                    approval_attempts=0,
                ),
                now=now,
            )
            approved = await repositories.authorizations.approve_authorization_request(
                request_id="active-req",
                code="raw-code",
                code_hash="active-code-hash",
                code_expires_at=now + 300,
                now=now,
                max_approval_attempts=3,
                approval_proof=PairingCodeHashProof(code_hash=fresh_pairing_hash),
            )
            assert approved is not None
            exchanged = await repositories.grants.exchange_authorization_code(
                code_hash="active-code-hash",
                access_token_hash="live-access-hash",
                refresh_token_hash="live-refresh-hash",
                family_id="fam-live",
                access_expires_at=now + 3600,
                refresh_expires_at=now + 86400,
                now=now,
            )
            assert exchanged is not None

            async with database.session_factory()() as session:
                auth_ids = tuple(
                    (
                        await session.scalars(
                            select(McpOAuthAuthorizationORM.request_id)
                        )
                    ).all()
                )
                pairing_hashes = tuple(
                    (
                        await session.scalars(select(McpOAuthPairingCodeORM.code_hash))
                    ).all()
                )
                token_hashes = set(
                    (await session.scalars(select(McpOAuthTokenORM.token_hash))).all()
                )

            assert auth_ids == ()
            assert pairing_hashes == (fresh_pairing_hash,)
            assert token_hashes == {
                "live-access-hash",
                "live-refresh-hash",
                "expired-refresh-latest",
            }
            connections = {
                item.client_id: item.status
                for item in await repositories.clients.list_client_connections(now=now)
            }
            assert connections == {
                "gc-client": LocalOAuthClientConnectionStatus.CONNECTED,
                "expired-client": LocalOAuthClientConnectionStatus.EXPIRED,
            }
        finally:
            await database.shutdown()

    anyio.run(scenario)


def test_local_oauth_rejects_an_expired_access_token() -> None:
    """An access token stops working at its expiry time, before any cleanup."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        expires_at = 2_000_000
        try:
            repositories = create_local_mcp_oauth_repositories(
                session_factory=database.session_factory()
            )
            await repositories.clients.save_client(
                client_id="client-1",
                client_secret_ciphertext=None,
                metadata={},
                issued_at=1,
                secret_expires_at=None,
            )
            async with database.session_factory()() as session, session.begin():
                session.add(
                    McpOAuthTokenORM(
                        token_hash="access-hash",
                        token_kind=LocalOAuthTokenKind.ACCESS.value,
                        family_id="family-1",
                        client_id="client-1",
                        scopes=["alexandria:mcp"],
                        resource=RESOURCE,
                        expires_at=expires_at,
                        revoked_at=None,
                        created_at=1,
                    )
                )
            live, expired = [
                await repositories.grants.get_token(
                    raw_token="raw-access",
                    token_hash="access-hash",
                    token_kind=LocalOAuthTokenKind.ACCESS,
                    now=now,
                )
                for now in (expires_at - 1, expires_at)
            ]
        finally:
            await database.shutdown()

        assert live is not None
        assert expired is None

    anyio.run(scenario)
