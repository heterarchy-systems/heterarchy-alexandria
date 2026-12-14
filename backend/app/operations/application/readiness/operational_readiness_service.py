"""Read-only operational readiness snapshot service."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.exc import SQLAlchemyError

from app.memory.application.contexts.records.context_service_ports import (
    ContextReadinessPort,
)
from app.memory.application.integration.context_projection_integrity_service import (
    ContextProjectionIntegrityService,
)
from app.memory.domain.entities.context_projection_integrity import (
    ContextProjectionIntegritySnapshot,
    unchecked_context_projection_integrity_snapshot,
)
from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionStatusReport,
)
from app.obsidian.application.service.obsidian_service_ports import (
    ObsidianReadinessPort,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianIndexError
from app.operations.application.readiness.operational_database_probe import (
    OperationalDatabaseProbe,
)
from app.operations.application.readiness.operational_readiness_cache import (
    OperationalReadinessCache,
)
from app.operations.application.readiness.operational_source_probe import (
    probe_vault_source,
    unknown_rag_health,
)
from app.operations.application.readiness.policy.operational_readiness_policy import (
    next_actions,
    readiness_blockers,
    readiness_status,
    readiness_warnings,
)
from app.operations.application.readiness.policy.operational_subsystem_snapshots import (
    graph_snapshot_from_status,
    rag_snapshot,
)
from app.operations.domain.entities.operational_readiness import (
    OperationalDatabaseSnapshot,
    OperationalGraphSnapshot,
    OperationalRagSnapshot,
    OperationalReadinessSnapshot,
    OperationalVaultSnapshot,
)
from app.operations.domain.event_enum.operational_readiness_enums import (
    OperationalReadinessStatus,
    OperationalReadinessWarningCode as _WarnCode,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextDomainError
from app.shared.exceptions.obsidian_exceptions import ObsidianDomainError
from app.shared.infrastructure.database import Database

__all__ = (
    "ContextReadinessPort",
    "ObsidianReadinessPort",
    "OperationalReadinessService",
)

type _VaultProbeResult = tuple[
    OperationalVaultSnapshot,
    tuple[ObsidianIndexError, ...],
    tuple[str | None, str | None],
]
type _DatabaseDependentsProbeResult = tuple[
    OperationalRagSnapshot,
    ContextProjectionIntegritySnapshot,
    OperationalGraphSnapshot,
    tuple[str | None, ...],
]


class GraphProjectionReadinessPort(Protocol):
    """Read-only graph projection status boundary."""

    async def status(self) -> ObsidianGraphProjectionStatusReport:
        """Return current graph projection status.

        Returns:
            Current graph projection status report.
        """


class OperationalReadinessService:
    """Build operational readiness snapshots without mutating runtime state."""

    def __init__(
        self,
        database: Database,
        context_service: ContextReadinessPort,
        obsidian_vault: ObsidianReadinessPort,
        readiness_cache: OperationalReadinessCache | None = None,
        projection_integrity_service: ContextProjectionIntegrityService | None = None,
        *,
        graph_projection_service: GraphProjectionReadinessPort,
    ) -> None:
        """Create service.

        Args:
            database: Shared database coordinator.
            context_service: Context/RAG readiness port.
            obsidian_vault: Obsidian vault readiness owner.
            readiness_cache: Optional fail-open short-lived snapshot cache.
            projection_integrity_service: Optional persisted full projection integrity reader.
            graph_projection_service: Canonical PostgreSQL graph status reader.
        """
        self._database_probe = OperationalDatabaseProbe(database)
        self._context_service = context_service
        self._obsidian_vault = obsidian_vault
        self._readiness_cache = readiness_cache
        self._projection_integrity_service = projection_integrity_service
        self._graph_projection_service = graph_projection_service

    async def snapshot(self) -> OperationalReadinessSnapshot:
        """Return current read-only operational readiness.

        Returns:
            Snapshot composed from database, vault, RAG, projection, and graph diagnostics.
        """
        cache = self._readiness_cache
        if cache is not None:
            cached = await cache.get()
            if cached is not None:
                return cached
        snapshot = await self._build_snapshot()
        if cache is not None:
            await cache.set(snapshot)
        return snapshot

    async def _build_snapshot(self) -> OperationalReadinessSnapshot:
        """Probe authoritative dependencies and build one fresh snapshot.

        Returns:
            Constructed snapshot.
        """
        started = datetime.now(UTC)
        database = await self._database_probe.snapshot()
        vault, index_errors, vault_warnings = await self._probe_vault(database)
        (
            rag,
            projection_integrity,
            graph,
            dep_warnings,
        ) = await self._probe_database_dependents(database)
        warnings = readiness_warnings(
            database=database,
            vault=vault,
            rag=rag,
            projection_integrity=projection_integrity,
        )
        warnings.extend(w for w in (*vault_warnings, *dep_warnings) if w is not None)
        blockers = readiness_blockers(warnings)
        status = readiness_status(
            database=database,
            vault=vault,
            rag=rag,
            warnings=warnings,
        )
        finished = datetime.now(UTC)
        return OperationalReadinessSnapshot(
            status=status,
            ready=status is OperationalReadinessStatus.READY,
            checked_at=finished,
            duration_ms=max(int((finished - started).total_seconds() * 1000), 0),
            vault=vault,
            database=database,
            rag=rag,
            warnings=tuple(warnings),
            blockers=tuple(blockers),
            next_actions=tuple(next_actions(warnings, index_errors=index_errors)),
            projection_integrity=projection_integrity,
            graph=graph,
        )

    async def _probe_vault(
        self,
        database: OperationalDatabaseSnapshot,
    ) -> _VaultProbeResult:
        """Probe vault metadata index and filesystem availability.

        Args:
            database: Current database reachability snapshot.

        Returns:
            Tuple of vault snapshot, index errors, and metadata/source probe warnings.
        """
        metadata_warning: str | None = None
        vault_status = None
        if database.reachable:
            try:
                vault_status = await self._obsidian_vault.status()
            except SQLAlchemyError, ObsidianDomainError, OSError, ValueError:
                metadata_warning = _WarnCode.METADATA_INDEX_UNAVAILABLE.value
        else:
            metadata_warning = (
                _WarnCode.METADATA_INDEX_SKIPPED_DATABASE_UNAVAILABLE.value
            )
        vault, index_errors, source_warning = await probe_vault_source(
            obsidian_vault=self._obsidian_vault,
            vault_status=vault_status,
        )
        return (
            vault,
            index_errors,
            (metadata_warning, source_warning),
        )

    async def _probe_database_dependents(
        self,
        database: OperationalDatabaseSnapshot,
    ) -> _DatabaseDependentsProbeResult:
        """Probe RAG health, projection integrity, and graph projection status.

        Args:
            database: Current database reachability snapshot.

        Returns:
            Tuple of RAG, projection integrity, and graph snapshots plus collected
            warning codes.
        """
        if not database.reachable:
            skipped = (
                _WarnCode.RAG_HEALTH_SKIPPED_DATABASE_UNAVAILABLE.value,
                _WarnCode.PROJECTION_INTEGRITY_SKIPPED_DATABASE_UNAVAILABLE.value,
                _WarnCode.GRAPH_PROJECTION_SKIPPED_DATABASE_UNAVAILABLE.value,
            )
            return (
                rag_snapshot(unknown_rag_health()),
                unchecked_context_projection_integrity_snapshot(),
                graph_snapshot_from_status(None),
                skipped,
            )
        warnings: list[str | None] = []
        try:
            rag_health = await self._context_service.rag_health_with_index_status()
        except SQLAlchemyError, MemoryContextDomainError, OSError, ValueError:
            rag_health = unknown_rag_health()
            warnings.append(_WarnCode.RAG_HEALTH_UNAVAILABLE.value)
        rag = rag_snapshot(rag_health)
        try:
            projection_integrity = (
                await self._projection_integrity_service.snapshot()
                if self._projection_integrity_service is not None
                else unchecked_context_projection_integrity_snapshot()
            )
        except SQLAlchemyError, MemoryContextDomainError, OSError, ValueError:
            projection_integrity = unchecked_context_projection_integrity_snapshot()
            warnings.append(_WarnCode.PROJECTION_INTEGRITY_UNAVAILABLE.value)
        try:
            graph = graph_snapshot_from_status(
                await self._graph_projection_service.status()
            )
        except SQLAlchemyError, OSError, ValueError, ObsidianDomainError:
            graph = graph_snapshot_from_status(None)
            warnings.append(_WarnCode.GRAPH_PROJECTION_UNAVAILABLE.value)
        return (
            rag,
            projection_integrity,
            graph,
            tuple(warnings),
        )
