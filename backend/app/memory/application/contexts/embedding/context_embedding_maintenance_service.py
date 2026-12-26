"""Coordinated Context embedding reindex and health readiness operations."""

from __future__ import annotations

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_service_ports import (
    ContextRecoveryPort,
)
from app.memory.domain.entities.context_read_models import (
    ContextReindexResult,
    RagDependencyHealth,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


class ContextEmbeddingMaintenanceService(ContextRecoveryPort):
    """Own atomic operator mutations and their embedding readiness view."""

    def __init__(
        self,
        embedding_service: ContextEmbeddingService,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
    ) -> None:
        """Bind one shared embedding engine and maintenance coordinator.

        Args:
            index_maintenance_coordinator: Shared task-owned maintenance lease.
        """
        self._embedding_service = embedding_service
        self._index_maintenance_coordinator = index_maintenance_coordinator

    @property
    def embedding_fingerprint_key(self) -> str | None:
        """Return the fingerprint captured by the shared embedding engine."""
        return self._embedding_service.embedding_fingerprint_key

    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        """Return RAG health including persisted embedding fingerprint status."""
        return await self._embedding_service.health_with_index_status()

    async def reindex_embeddings(
        self,
        limit: int = 100,
        force: bool = False,
    ) -> ContextReindexResult:
        """Backfill or rebuild embeddings for stored context chunks."""
        async with self._index_maintenance_coordinator.operation(
            "embedding_reindex",
            wait=True,
        ):
            result = await self._embedding_service.reindex(limit=limit, force=force)
            self._embedding_service.health_service.invalidate_cache()
            return result
