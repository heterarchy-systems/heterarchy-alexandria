"""FastAPI contracts for canonical PostgreSQL graph projection status."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from tests.config_test_data import application_container

from app.main import app as default_app
from app.main import create_app


def test_projection_status_uses_postgresql_graph_authority(tmp_path: Path) -> None:
    """Graph status should be available without any external graph service."""
    app = create_app(
        application_container(
            obsidian_vault_path=str(tmp_path / "vault"),
            obsidian_vault_config_path=str(tmp_path / "vault-config.json"),
        )
    )

    try:
        with TestClient(
            app, base_url="http://localhost", raise_server_exceptions=False
        ) as client:
            response = client.get("/obsidian/graph/projection/status")
    finally:
        default_app.state.container.wire()

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready"
    assert payload["graph_read_model"] == "postgresql"
    assert payload["enabled"] is True
    assert payload["node_count"] == 0
    assert payload["edge_count"] == 0
    assert payload["projection_version"] == 1
    assert payload["errors"] == []
