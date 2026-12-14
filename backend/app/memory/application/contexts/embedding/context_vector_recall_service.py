"""Vector recall orchestration across configured Context search sources."""

from __future__ import annotations

import asyncio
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

    def should_precompute_query_embedding(self, query: str) -> bool:
        """Return whether a cold query embedding can be precomputed off-thread.

        Args:
            query: Search query text.

        Returns:
            True when a provider is configured and no cached or in-flight vector exists.
        """
        provider = self._provider
        if provider is None:
            return False
        cache = current_recall_request_cache()
        if cache is None:
            return True
        cache_key = (provider.fingerprint().key(), query)
        return (
            cache_key not in cache.query_vectors
            and cache_key not in cache.inflight_query_vectors
        )

    async def embed_query(self, query: str) -> tuple[float, ...] | None:
        """Compute or reuse one validated query embedding with single-flight caching.

        Args:
            query: Search query text.

        Returns:
            Normalized query vector tuple, or None when no provider is configured.

        Raises:
            MemoryContextValidationError: When the provider returns unexpected dimensions.
        """
        provider = self._provider
        if provider is None:
            return None
        fingerprint_key = provider.fingerprint().key()
        cache = current_recall_request_cache()
        if cache is None:
            return await _compute_query_embedding(provider, query)
        cache_key = (fingerprint_key, query)
        cached_vector = cache.query_vectors.get(cache_key)
        if cached_vector is not None:
            return cached_vector
        inflight = cache.inflight_query_vectors.get(cache_key)
        if inflight is not None:
            return await asyncio.shield(inflight)
        future: asyncio.Future[tuple[float, ...]] = (
            asyncio.get_running_loop().create_future()
        )
        cache.inflight_query_vectors[cache_key] = future
        try:
            query_embedding = await _compute_query_embedding(provider, query)
            cache.query_vectors[cache_key] = query_embedding
            future.set_result(query_embedding)
            return query_embedding
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
                future.exception()
            raise
        finally:
            cache.inflight_query_vectors.pop(cache_key, None)

    async def search(
        self,
        query: str,
        recall_filter: ContextRecallFilter,
        query_embedding: tuple[float, ...] | None = None,
    ) -> list[ContextSearchMatch]:
        """Search configured sources with one query embedding.

        Args:
            query: Search query text.
            recall_filter: Validated recall and scope filters.
            query_embedding: Optional precomputed query embedding tuple.

        Returns:
            Ranked vector matches across configured sources.
        """
        provider = self._provider
        if provider is None:
            return []
        fingerprint_key = provider.fingerprint().key()
        resolved_embedding = (
            query_embedding
            if query_embedding is not None
            else await self.embed_query(query)
        )
        if resolved_embedding is None:
            return []
        if len(resolved_embedding) != provider.dimensions:
            raise MemoryContextValidationError(
                "Embedding provider returned an unexpected dimension"
            )
        recall = ContextVectorRecall(
            query_embedding=resolved_embedding,
            model_name=provider.model_name,
            dimensions=provider.dimensions,
            fingerprint_key=fingerprint_key,
            recall_filter=recall_filter,
        )
        matches: list[ContextSearchMatch] = []
        for source in self._search_sources:
            matches.extend(await source.search_vector(recall))
        return self._retrieval_kernel_provider.rank_best(matches, recall_filter.limit)


async def _compute_query_embedding(
    provider: EmbeddingProvider,
    query: str,
) -> tuple[float, ...]:
    """Run synchronous query embedding off-thread and validate dimensions."""
    raw_embedding = await _embed_query(provider, query)
    if len(raw_embedding) != provider.dimensions:
        raise MemoryContextValidationError(
            "Embedding provider returned an unexpected dimension"
        )
    return tuple(raw_embedding)


async def _embed_query(provider: EmbeddingProvider, text: str) -> list[float]:
    """Dispatch synchronous query embedding computation through AnyIO worker capacity."""
    return await run_critical_sync(partial(provider.embed_query, text))
