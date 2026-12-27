"""Operational readiness router contracts."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from dependency_injector import providers
from fastapi.testclient import TestClient
from tests.config_test_data import application_container

from app.main import app as default_app
from app.main import create_app
from app.memory.domain.entities.context_read_models import (
    ContextEmbeddingSourceStatus,
    RagDependencyHealth,
)
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianVaultLocation,
    ObsidianVaultStatus,
)


class _FakeContextMaintenanceService:
    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        return RagDependencyHealth(
            fts=RagHealthState.HEALTHY,
            vector=RagHealthState.HEALTHY,
            embedding=RagHealthState.REINDEX_REQUIRED,
            default_strategy=RagStrategy.FTS_ONLY,
            model_name="test-model",
            dimensions=3,
            fingerprint={"provider": "test"},
            warnings=["embedding mismatch"],
            source_statuses=[
                ContextEmbeddingSourceStatus(
                    source_name="obsidian_vault",
                    status=RagHealthState.REINDEX_REQUIRED,
                    total_rows=459,
                    current_rows=0,
                    stale_rows=459,
                    missing_rows=459,
                    current_fingerprint={"provider": "test"},
                    stored_fingerprints=[],
                )
            ],
        )


class _FakeObsidianService:
    def __init__(self, tmp_path: Path) -> None:
        self._tmp_path = tmp_path

    def vault_location(self) -> ObsidianVaultLocation:
        vault = self._tmp_path / "vault"
        (vault / "Alexandria").mkdir(parents=True, exist_ok=True)
        return ObsidianVaultLocation(
            vault_path=str(vault),
            alexandria_root="Alexandria",
        )

    async def status(self) -> ObsidianVaultStatus:
        vault = self._tmp_path / "vault"
        root = vault / "Alexandria"
        root.mkdir(parents=True, exist_ok=True)
        return ObsidianVaultStatus(
            vault_path=str(vault),
            alexandria_root="Alexandria",
            vault_exists=True,
            alexandria_root_exists=True,
            indexed_notes=3,
            stale_notes=0,
            error_notes=0,
        )


def test_fastapi_resolves_readiness_dependencies(
    tmp_path: Path,
) -> None:
    """FastAPI requests must never leak dependency-injector Provide markers."""

    app = create_app(
        application_container(
            obsidian_vault_path=str(tmp_path / "vault"),
            obsidian_vault_config_path=str(tmp_path / "vault-config.json"),
        )
    )
    root_container = app.state.container
    try:
        with (
            root_container.memory.context_retrieval_runtime.override(
                providers.Object(
                    SimpleNamespace(
                        maintenance=_FakeContextMaintenanceService(),
                    )
                )
            ),
            root_container.obsidian.obsidian_runtime.override(
                providers.Object(
                    SimpleNamespace(
                        vault=_FakeObsidianService(tmp_path),
                    )
                )
            ),
            TestClient(
                app, base_url="http://localhost", raise_server_exceptions=False
            ) as client,
        ):
            readiness_response = client.get("/operations/readiness")
    finally:
        default_app.state.container.wire()

    assert readiness_response.status_code == 200
    assert "reconciliation" not in readiness_response.json()
