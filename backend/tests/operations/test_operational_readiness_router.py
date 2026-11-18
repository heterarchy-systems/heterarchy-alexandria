"""Operational readiness router contracts."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import anyio
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from tests.config_test_data import application_container
from tests.operations.operational_readiness_fakes import HealthyGraphProjectionService

from app.main import app as default_app, create_app
from app.memory.domain.entities.context_read_models import (
    ContextEmbeddingSourceStatus,
    ContextPack,
    RagDependencyHealth,
)
from app.memory.domain.entities.memory_reconciliation_diagnostics import (
    MemoryReconciliationDiagnostics,
)
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.obsidian.application.service.obsidian_service_ports import (
    ObsidianReadPort,
    ObsidianRecoveryPort,
    ObsidianRevalidationPort,
    ObsidianSearchPort,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianVaultStatus
from app.operations.application.readiness.operational_readiness_cache import (
    NoopOperationalReadinessCache,
)
from app.operations.application.readiness.operational_readiness_service import (
    OperationalReadinessService,
)
from app.operations.application.recovery.execution.recovery_run_contracts import (
    ObsidianRecoverySources,
)
from app.operations.interface.routers.operational_readiness_router import (
    operational_capabilities,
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


class _FakeContextSearchService:
    async def readiness_canary(
        self,
        query: str,
        strategy: RagStrategy,
        limit: int,
    ) -> ContextPack:
        """Return one deterministic successful Context Pack canary result.

        Args:
            query: Canary query text.
            strategy: Required retrieval strategy.
            limit: Multi-result candidate limit.

        Returns:
            Deterministic Context Pack preserving the requested strategy.
        """
        if limit < 3:
            raise AssertionError("readiness canary must exercise multiple candidates")
        return ContextPack(
            query=query,
            strategy=strategy,
            effective_strategy=strategy,
            warnings=(),
            recall_scopes=(),
            matches=(),
            context_pack="# Alexandria Context Pack\n",
        )


class _FakeObsidianService:
    def __init__(self, tmp_path: Path) -> None:
        self._tmp_path = tmp_path

    def vault_location(self) -> SimpleNamespace:
        vault = self._tmp_path / "vault"
        (vault / "Alexandria").mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(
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


def _recovery_sources(vault: _FakeObsidianService) -> ObsidianRecoverySources:
    unused = SimpleNamespace()
    return ObsidianRecoverySources(
        vault=cast(ObsidianRecoveryPort, vault),
        reader=cast(ObsidianReadPort, unused),
        search=cast(ObsidianSearchPort, unused),
        revalidation=ObsidianRevalidationPort(),
        data_integrity=None,
    )


class _BackupOnlyObsidianService:
    def __init__(self, tmp_path: Path) -> None:
        self._tmp_path = tmp_path

    def vault_location(self) -> SimpleNamespace:
        vault = self._tmp_path / "vault"
        (vault / "Alexandria").mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(
            vault_path=str(vault),
            alexandria_root="Alexandria",
        )

    async def status(self) -> ObsidianVaultStatus:
        raise AssertionError("backup must not open an index-status transaction")


class _FakeReconciliationService:
    async def snapshot(self) -> MemoryReconciliationDiagnostics:
        return MemoryReconciliationDiagnostics(
            reachable=True,
            total_contexts=0,
            temporal_state_count=0,
            missing_temporal_states=0,
            total_plans=0,
            pending_review_plans=0,
            total_results=0,
            partial_apply_results=0,
            failed_results=0,
            open_conflicts=0,
            reviewing_conflicts=0,
            hard_delete_results=0,
            latest_failure_code=None,
            latest_failure_at=None,
        )


def test_operational_readiness_route_returns_snapshot_payload(tmp_path: Path) -> None:
    """GET handler should expose the read-only snapshot response contract."""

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
                reconciliation_service=None,
                readiness_cache=NoopOperationalReadinessCache(),
                graph_projection_service=HealthyGraphProjectionService(),
                obsidian_data_integrity=None,
            )
            response = await operational_readiness(service=service)
            return response.model_dump(mode="json")
        finally:
            await database.shutdown()

    payload = anyio.run(scenario)

    assert payload["status"] == "DEGRADED_FTS_ONLY"
    assert payload["ready"] is False
    database_payload = payload["database"]
    assert isinstance(database_payload, dict)
    assert database_payload["reachable"] is True
    assert database_payload["integrity"] == "HEALTHY"
    assert isinstance(database_payload["schema_version"], str)
    assert database_payload["corruption_detected"] is False
    assert payload["vault"]["indexed_notes"] == 3
    assert payload["rag"]["effective_strategy"] == "FTS_ONLY"
    assert payload["rag"]["source_statuses"] == [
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
    assert payload["active_recovery_run_id"] is None
    assert payload["last_successful_recovery_run_id"] is None
    assert payload["warnings"] == ["rag_embedding_reindex_required"]
    assert payload["next_actions"] == ["reindex_embeddings"]


def test_operational_capabilities_keep_core_ready_without_embeddings(
    tmp_path: Path,
) -> None:
    """Semantic degradation must not falsely block durable FTS-backed memory."""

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
                reconciliation_service=None,
                readiness_cache=NoopOperationalReadinessCache(),
                graph_projection_service=HealthyGraphProjectionService(),
                obsidian_data_integrity=None,
            )
            response = await operational_capabilities(service=service)
            return response.model_dump(mode="json")
        finally:
            await database.shutdown()

    payload = anyio.run(scenario)

    assert payload["core_memory"]["state"] == "READY"
    assert payload["core_memory"]["ready"] is True
    assert payload["core_memory"]["blockers"] == []
    assert payload["core_memory"]["warnings"] == []
    assert payload["semantic_retrieval"]["state"] == "DEGRADED"
    assert payload["semantic_retrieval"]["ready"] is False
    assert "rag_embedding_not_healthy" in payload["semantic_retrieval"]["blockers"]


def test_fastapi_resolves_readiness_and_recovery_dependencies(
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
                        search=_FakeContextSearchService(),
                    )
                )
            ),
            root_container.obsidian.obsidian_runtime.override(
                providers.Object(
                    SimpleNamespace(
                        vault=_FakeObsidianService(tmp_path),
                        inventory=None,
                    )
                )
            ),
            root_container.obsidian.recovery_sources.override(
                providers.Object(_recovery_sources(_FakeObsidianService(tmp_path)))
            ),
            root_container.memory.memory_reconciliation_readiness_service.override(
                providers.Object(_FakeReconciliationService())
            ),
            TestClient(app, raise_server_exceptions=False) as client,
        ):
            readiness_response = client.get("/operations/readiness")
            capabilities_response = client.get("/operations/capabilities")
            recovery_response = client.post(
                "/operations/recovery/plan",
                json={"idempotency_key": "fastapi-di-contract"},
            )
    finally:
        default_app.state.container.wire(packages=_ROUTER_PACKAGES)

    assert readiness_response.status_code == 200
    assert readiness_response.json()["reconciliation"]["configured"] is True
    assert capabilities_response.status_code == 200
    capabilities_payload = capabilities_response.json()
    assert capabilities_payload["core_memory"]["ready"] is True
    assert {
        "source",
        "metadata_index",
        "fts",
        "vector",
        "embedding",
        "graph",
        "reconciliation",
    } <= capabilities_payload.keys()
    assert recovery_response.status_code == 200
    assert recovery_response.json()["idempotency_key"] == "fastapi-di-contract"
