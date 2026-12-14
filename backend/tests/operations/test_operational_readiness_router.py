"""Operational readiness router contracts."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from tests.config_test_data import application_container
from tests.operations.operational_readiness_fakes import HealthyGraphProjectionService

from app.main import app as default_app, create_app
from app.memory.domain.entities.context_read_models import (
    ContextEmbeddingSourceStatus,
    RagDependencyHealth,
)
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianVaultLocation,
    ObsidianVaultStatus,
)
from app.operations.application.readiness.operational_readiness_cache import (
    NoopOperationalReadinessCache,
)
from app.operations.application.readiness.operational_readiness_service import (
    OperationalReadinessService,
)
from app.operations.interface.routers.operational_readiness_router import (
    operational_readiness,
)
from app.shared.infrastructure.database import Database

_ROUTER_PACKAGES = [
    "app.connections.interface.routers",
    "app.memory.interface.routers",
    "app.obsidian.interface.routers",
    "app.operations.interface.routers",
]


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


def test_operational_readiness_route_returns_snapshot_payload(tmp_path: Path) -> None:
    """GET handler should expose the core read-only snapshot response contract."""

    async def scenario() -> dict[str, object]:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
            create_schema=True,
        )
        await database.initialize()
        try:
            service = OperationalReadinessService(
                database=database,
                context_service=_FakeContextMaintenanceService(),
                obsidian_vault=_FakeObsidianService(tmp_path),
                readiness_cache=NoopOperationalReadinessCache(),
                graph_projection_service=HealthyGraphProjectionService(),
            )
            response = await operational_readiness(service=service)
            return response.model_dump(mode="json")
        finally:
            await database.shutdown()

    payload = anyio.run(scenario)

    assert payload["status"] == "DEGRADED_FTS_ONLY"
    assert payload["overall_status"] == "DEGRADED"
    assert payload["ready"] is False
    database_payload = payload["database"]
    assert isinstance(database_payload, dict)
    assert database_payload["reachable"] is True
    assert database_payload["integrity"] == "HEALTHY"
    assert isinstance(database_payload["schema_version"], str)
    assert database_payload["corruption_detected"] is False
    vault_payload = payload["vault"]
    assert isinstance(vault_payload, dict)
    assert vault_payload["exists"] is True
    assert vault_payload["readable"] is True
    assert vault_payload["indexed_notes"] == 3
    rag_payload = payload["rag"]
    assert isinstance(rag_payload, dict)
    assert rag_payload["fts"] == "HEALTHY"
    assert rag_payload["vector"] == "HEALTHY"
    assert rag_payload["embedding"] == "REINDEX_REQUIRED"
    assert rag_payload["effective_strategy"] == "FTS_ONLY"
    assert rag_payload["source_statuses"] == [
        {
            "source_name": "obsidian_vault",
            "status": "REINDEX_REQUIRED",
            "total_rows": 459,
            "current_rows": 0,
            "stale_rows": 459,
            "missing_rows": 459,
            "current_fingerprint": {"provider": "test"},
            "stored_fingerprints": [],
        }
    ]
    assert payload["warnings"] == ["rag_embedding_reindex_required"]
    assert payload["next_actions"] == ["reindex_embeddings"]
    assert "graph" in payload
    assert "projection_integrity" in payload
    for retired_field in (
        "runtime",
        "retrieval_canary",
        "compile_receipt",
        "data_integrity",
        "active_recovery_run_id",
        "last_successful_recovery_run_id",
    ):
        assert retired_field not in payload


def test_fastapi_resolves_readiness_dependencies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FastAPI requests must never leak dependency-injector Provide markers."""

    database_url = os.environ["DATABASE_URL"]
    database = Database(
        database_url=database_url,
        create_schema=True,
    )
    anyio.run(database.initialize)
    anyio.run(database.shutdown)
    monkeypatch.setenv("DATABASE_URL", database_url)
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
            TestClient(app, raise_server_exceptions=False) as client,
        ):
            readiness_response = client.get("/operations/readiness")
    finally:
        default_app.state.container.wire(packages=_ROUTER_PACKAGES)

    assert readiness_response.status_code == 200
    assert "reconciliation" not in readiness_response.json()
