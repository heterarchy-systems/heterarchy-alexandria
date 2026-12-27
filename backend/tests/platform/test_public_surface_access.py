"""Public-host access boundaries for the locally operated backend."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.config_test_data import application_container

from app.main import app as default_app
from app.main import create_app
from app.mcp_server.type_validate.oauth.mcp_auth_enums import McpAuthMode


def _create_public_oauth_test_app() -> FastAPI:
    """Build the public-surface test app with local OAuth explicitly enabled."""
    return create_app(
        application_container(
            mcp_auth_mode=McpAuthMode.LOCAL_OAUTH2,
            mcp_oauth_issuer="https://alexandria.example",
            mcp_oauth_resource="https://alexandria.example/mcp",
            mcp_local_approval_key="test-approval-key-24-chars",
        )
    )


def test_public_host_exposes_only_mcp_oauth_protocol_routes() -> None:
    """A tunnel host must not expose operator UI or backend management APIs."""
    test_app = _create_public_oauth_test_app()
    try:
        with TestClient(test_app, base_url="https://alexandria.example") as client:
            blocked = {
                "/": client.get("/"),
                "/connect": client.get("/connect"),
                "/connect/status": client.get("/connect/status"),
                "/connect/mcp": client.get("/connect/mcp"),
                "/operations/readiness": client.get("/operations/readiness"),
                "/operations/skills/contract-status": client.get(
                    "/operations/skills/contract-status"
                ),
                "/docs": client.get("/docs"),
            }
            live = client.get("/health/live")
            authorization_metadata = client.get(
                "/.well-known/oauth-authorization-server"
            )
            resource_metadata = client.get("/.well-known/oauth-protected-resource/mcp")
            unauthenticated_mcp = client.get("/mcp")
    finally:
        default_app.state.container.wire()

    assert {path: response.status_code for path, response in blocked.items()} == {
        "/": 403,
        "/connect": 403,
        "/connect/status": 403,
        "/connect/mcp": 403,
        "/operations/readiness": 403,
        "/operations/skills/contract-status": 403,
        "/docs": 403,
    }
    assert all(
        response.headers["cache-control"] == "no-store" for response in blocked.values()
    )
    assert live.status_code == 200
    assert authorization_metadata.status_code == 200
    assert resource_metadata.status_code == 200
    assert unauthenticated_mcp.status_code == 401
