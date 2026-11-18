"""Coordinated Context embedding reindex and soft-rebuild operations."""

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
    ContextSoftRebuildResult,
    RagDependencyHealth,
)
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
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
        async with self._index_maintenance_coordinator.operation("embedding_reindex"):
            return await self._embedding_service.reindex(
                limit=limit, force=force, note_ids=note_ids
            )

    async def soft_rebuild_embeddings(
        self,
        limit: int = 100,
        verification_query: str | None = None,
        project: str | None = None,
    ) -> ContextSoftRebuildResult:
        """Rebuild embeddings without deleting source Context or note records.

        Args:
            limit: Maximum chunks to rebuild in this batch.
            verification_query: Optional query to run after the rebuild.
            project: Optional project filter for the verification query.

        Returns:
            Operator-facing soft rebuild report.
        """
        async with self._index_maintenance_coordinator.operation(
            "embedding_soft_rebuild"
        ):
            before = await self._embedding_service.health_with_index_status()
            source_status_before = await self._embedding_service.source_statuses()
            reindex = await self._embedding_service.reindex(limit=limit, force=True)
            after = await self._embedding_service.health_with_index_status()
            source_status_after = await self._embedding_service.source_statuses()
            verification_context_ids: tuple[str, ...] = ()
            verification_warnings: tuple[str, ...] = ()
            if verification_query is not None and verification_query.strip():
                verification = await self._search_service.search(
                    query=verification_query,
                    strategy=RagStrategy.HYBRID,
                    limit=min(limit, 10),
                    project=project,
                )
                verification_context_ids = tuple(
                    dict.fromkeys(match.context.id for match in verification.matches)
                )
                verification_warnings = verification.warnings
            warnings = list(reindex.warnings)
            if after.embedding is RagHealthState.REINDEX_REQUIRED:
                warnings.append(
                    "Soft rebuild batch incomplete; rerun with a higher limit or repeat "
                    "until after.embedding is HEALTHY."
                )
            return ContextSoftRebuildResult(
                mode="soft_embedding_vector_rebuild",
                source_preservation=(
                    "Source contexts, Obsidian notes, and memory records are preserved; "
                    "only chunk embedding metadata/vector fields are rewritten."
                ),
                hard_delete_performed=False,
                before=before,
                source_status_before=tuple(source_status_before),
                reindex=reindex,
                after=after,
                source_status_after=tuple(source_status_after),
                verification_query=verification_query,
                verification_matches=len(verification_context_ids),
                verification_context_ids=verification_context_ids,
                verification_warnings=verification_warnings,
                warnings=tuple(warnings),
            )
