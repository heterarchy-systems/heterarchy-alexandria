"""Context embedding health, vector recall, and index lifecycle facade."""

from __future__ import annotations

from app.memory.application.contexts.embedding.context_embedding_health_service import (
    ContextEmbeddingHealthService,
    RecallHealthTtlCache,
)
from app.memory.application.contexts.embedding.context_embedding_reindex_service import (
    ContextEmbeddingBatchTransaction,
    ContextEmbeddingReindexService,
)
from app.memory.application.contexts.embedding.context_vector_recall_service import (
    ContextVectorRecallService,
)
from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.domain.entities.context_read_models import (
    ContextReindexResult,
    RagDependencyHealth,
)
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    IContextRetrievalKernelProvider,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)


class ContextEmbeddingService:
    """Expose stable embedding APIs through focused health, rebuild, and recall services."""

    def __init__(
        self,
        provider: EmbeddingProvider | None,
        vector_retrieval_enabled: bool,
        search_sources: list[IContextSearchSource],
        retrieval_kernel_provider: IContextRetrievalKernelProvider,
        batch_transaction: ContextEmbeddingBatchTransaction,
        health_cache: RecallHealthTtlCache,
    ) -> None:
        """Create focused embedding collaborators.

        Args:
            batch_transaction: Required transaction boundary per batch.
            health_cache: Shared monotonic TTL cache for `recall_health()`.
        """
        self._embedding_fingerprint_key = (
            provider.fingerprint().key() if provider is not None else None
        )
        self._health_service = ContextEmbeddingHealthService(
            provider=provider,
            vector_retrieval_enabled=vector_retrieval_enabled,
            search_sources=search_sources,
            health_cache=health_cache,
        )
        self._reindex_service = ContextEmbeddingReindexService(
            provider=provider,
            search_sources=search_sources,
            health_service=self._health_service,
            batch_transaction=batch_transaction,
        )
        self._vector_recall_service = ContextVectorRecallService(
            provider=provider,
            search_sources=search_sources,
            retrieval_kernel_provider=retrieval_kernel_provider,
        )

    @property
    def embedding_fingerprint_key(self) -> str | None:
        """Return the embedding fingerprint captured at engine construction."""
        return self._embedding_fingerprint_key

    @property
    def vector_recall(self) -> ContextVectorRecallService:
        """Return the underlying vector recall service."""
        return self._vector_recall_service

    async def recall_health(self) -> RagDependencyHealth:
        """Return lightweight embedding health for one search request."""
        return await self._health_service.recall_health()

    async def health_with_index_status(self) -> RagDependencyHealth:
        """Return dependency health including persisted fingerprint status."""
        return await self._health_service.health_with_index_status()

    async def reindex(
        self,
        limit: int = 100,
        force: bool = False,
    ) -> ContextReindexResult:
        """Backfill or rebuild embeddings for stored context chunks."""
        return await self._reindex_service.reindex(limit=limit, force=force)
