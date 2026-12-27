"""Operational readiness cache integration contracts."""

from __future__ import annotations

import os
from pathlib import Path

import anyio
from tests.operations.operational_readiness_fakes import HealthyGraphProjectionService

from app.memory.domain.entities.context_read_models import RagDependencyHealth
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianVaultLocation,
    ObsidianVaultStatus,
)
from app.operations.application.readiness.operational_readiness_cache import (
    InMemoryOperationalReadinessCache,
    NoopOperationalReadinessCache,
)
from app.operations.application.readiness.operational_readiness_service import (
    OperationalReadinessService,
)
from app.operations.domain.entities.operational_readiness import (
    OperationalReadinessSnapshot,
)
from app.shared.infrastructure.database import Database


class _CountingContextService:
    def __init__(self) -> None:
        self.calls = 0

    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        self.calls += 1
        return RagDependencyHealth(
            fts=RagHealthState.HEALTHY,
            vector=RagHealthState.HEALTHY,
            embedding=RagHealthState.HEALTHY,
            default_strategy=RagStrategy.HYBRID,
            model_name="test-model",
            dimensions=3,
            fingerprint={"provider": "test"},
            warnings=(),
        )


class _CountingObsidianService:
    def __init__(self, tmp_path: Path) -> None:
        self.calls = 0
        vault = tmp_path / "vault"
        root = vault / "Alexandria"
        root.mkdir(parents=True, exist_ok=True)
        self._location = ObsidianVaultLocation(
            vault_path=str(vault),
            alexandria_root="Alexandria",
        )
        self._status = ObsidianVaultStatus(
            vault_path=str(vault),
            alexandria_root="Alexandria",
            vault_exists=True,
            alexandria_root_exists=True,
            indexed_notes=3,
            stale_notes=0,
            error_notes=0,
            index_errors=(),
        )

    def vault_location(self) -> ObsidianVaultLocation:
        return self._location

    async def status(self) -> ObsidianVaultStatus:
        self.calls += 1
        return self._status


async def _fresh_snapshot(
    *,
    database: Database,
    tmp_path: Path,
) -> OperationalReadinessSnapshot:
    service = OperationalReadinessService(
        database=database,
        context_service=_CountingContextService(),
        obsidian_vault=_CountingObsidianService(tmp_path),
        graph_projection_service=HealthyGraphProjectionService(),
        readiness_cache=NoopOperationalReadinessCache(),
    )
    return await service.snapshot()


def test_in_memory_operational_readiness_cache_enforces_monotonic_ttl(
    tmp_path: Path,
) -> None:
    """InMemoryOperationalReadinessCache serves hits within monotonic TTL and expires deterministically."""

    async def scenario() -> None:
        now = 50.0

        def fake_clock() -> float:
            return now

        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        try:
            snapshot = await _fresh_snapshot(database=database, tmp_path=tmp_path)
            cache = InMemoryOperationalReadinessCache(ttl_seconds=5.0, clock=fake_clock)
            assert await cache.get() is None

            await cache.set(snapshot)
            assert await cache.get() is snapshot

            now = 54.9
            assert await cache.get() is snapshot

            now = 55.0
            assert await cache.get() is None
        finally:
            await database.shutdown()

    anyio.run(scenario)
