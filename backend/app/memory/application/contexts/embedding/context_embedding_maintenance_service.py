"""Coordinated Context embedding reindex and health readiness operations."""

from __future__ import annotations

from collections.abc import Sequence

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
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
        search_service: ContextSearchService,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
    ) -> None:
        """Bind one shared embedding/search graph and maintenance coordinator.

        Args:
            embedding_service: Embedding health, indexing and vector engine.
            search_service: Verification search using the same embedding engine.
            index_maintenance_coordinator: Shared task-owned maintenance lease.
        """
        self._embedding_service = embedding_service
        self._search_service = search_service
        self._index_maintenance_coordinator = index_maintenance_coordinator

    @property
    def embedding_fingerprint_key(self) -> str | None:
        """Return the fingerprint captured by the shared embedding engine."""
        return self._embedding_service.embedding_fingerprint_key

    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        """Return RAG health including persisted embedding fingerprint status.

        Returns:
            Health state that marks vector recall unavailable on mismatch.
        """
        return await self._embedding_service.health_with_index_status()

    async def reindex_embeddings(
        self,
        limit: int = 100,
        force: bool = False,
        note_ids: Sequence[str] | None = None,
    ) -> ContextReindexResult:
        """Backfill or rebuild embeddings for stored context chunks.

        Args:
            limit: Maximum chunks to reindex in this batch.
            force: Whether matching embeddings should be rebuilt.
            note_ids: Optional compile-driven note restriction for sources that
                support it.

        Returns:
            Context embedding reindex result.
        """
        async with self._index_maintenance_coordinator.operation(
            "embedding_reindex",
            wait=True,
        ):
            result = await self._embedding_service.reindex(
                limit=limit, force=force, note_ids=note_ids
            )
            self._embedding_service.health_service.invalidate_cache()
            return result
