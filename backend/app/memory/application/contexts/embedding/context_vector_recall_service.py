"""Vector recall orchestration across configured Context search sources."""

from __future__ import annotations

from functools import partial

from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.application.retrieval.recall.recall_request_cache import (
    current_recall_request_cache,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    ContextVectorRecall,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    IContextRetrievalKernelProvider,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.infrastructure.critical_task import run_critical_sync


class ContextVectorRecallService:
    """Create one query embedding and rank matches across Context sources."""

    def __init__(
        self,
        provider: EmbeddingProvider | None,
        search_sources: list[IContextSearchSource],
        retrieval_kernel_provider: IContextRetrievalKernelProvider,
    ) -> None:
        """Initialize vector recall dependencies.

        Args:
            provider: Optional embedding provider.
            search_sources: Configured Context retrieval sources.
            retrieval_kernel_provider: Single authoritative retrieval-ranking provider.
        """
        self._provider = provider
        self._search_sources = search_sources
        self._retrieval_kernel_provider = retrieval_kernel_provider

    async def search(
        self,
        query: str,
        recall_filter: ContextRecallFilter,
    ) -> list[ContextSearchMatch]:
        """Search configured sources with one query embedding.

        Args:
            query: Search query text.
            recall_filter: Validated recall and scope filters.

        Returns:
            Ranked vector matches across configured sources.
        """
        provider = self._provider
        if provider is None:
            return []
        fingerprint = provider.fingerprint()
        fingerprint_key = fingerprint.key()
        cache = current_recall_request_cache()
        cache_key = (fingerprint_key, query)
        cached_vector = (
            cache.query_vectors.get(cache_key) if cache is not None else None
        )
        if cached_vector is not None:
            query_embedding = cached_vector
        else:
            raw_embedding = await _embed_query(provider, query)
            if len(raw_embedding) != provider.dimensions:
                raise MemoryContextValidationError(
                    "Embedding provider returned an unexpected dimension"
                )
            query_embedding = tuple(raw_embedding)
            if cache is not None:
                cache.query_vectors[cache_key] = query_embedding
        if len(query_embedding) != provider.dimensions:
            raise MemoryContextValidationError(
                "Embedding provider returned an unexpected dimension"
            )
        recall = ContextVectorRecall(
            query_embedding=query_embedding,
            model_name=provider.model_name,
            dimensions=provider.dimensions,
            fingerprint_key=fingerprint_key,
            recall_filter=recall_filter,
        )
        matches: list[ContextSearchMatch] = []
        for source in self._search_sources:
            matches.extend(await source.search_vector(recall))
        return self._retrieval_kernel_provider.rank_best(matches, recall_filter.limit)


async def _embed_query(provider: EmbeddingProvider, text: str) -> list[float]:
    return await run_critical_sync(partial(provider.embed_query, text))
