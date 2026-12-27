"""Vector recall orchestration across configured Context search sources."""

from __future__ import annotations

import asyncio

import anyio.to_thread
from anyio.lowlevel import RunVar

from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.application.retrieval.recall.recall_request_cache import (
    QueryVectorKey,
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
from app.shared.infrastructure.critical_task import wait_for_critical_task


class _ActiveQueries:
    """Own only in-flight inference in one loop, bounded by its shared thread pool."""

    def __init__(self) -> None:
        self.workers: dict[QueryVectorKey, asyncio.Task[tuple[float, ...]]] = {}
        self.capacity: asyncio.Event | None = None

    async def compute(
        self, provider: EmbeddingProvider, query: str, key: QueryVectorKey
    ) -> tuple[float, ...]:
        limiter = anyio.to_thread.current_default_thread_limiter()
        while key not in self.workers and len(self.workers) >= limiter.total_tokens:
            if self.capacity is None:
                self.capacity = asyncio.Event()
            await self.capacity.wait()
        if (worker := self.workers.get(key)) is not None:
            return await asyncio.shield(worker)

        worker = asyncio.create_task(
            anyio.to_thread.run_sync(_query_vector, provider, query, limiter=limiter),
            name="query-embedding",
        )
        self.workers[key] = worker
        try:
            return await wait_for_critical_task(worker)
        finally:
            del self.workers[key]
            if self.capacity is not None:
                self.capacity.set()
                # A waited asyncio.Event would keep its RunVar loop alive.
                self.capacity = None


_active_queries = RunVar[_ActiveQueries]("active_query_embeddings")


class ContextVectorRecallService:
    """Create one query embedding and rank matches across Context sources."""

    def __init__(
        self,
        provider: EmbeddingProvider | None,
        search_sources: list[IContextSearchSource],
        retrieval_kernel_provider: IContextRetrievalKernelProvider,
    ) -> None:
        self._provider = provider
        self._search_sources = search_sources
        self._retrieval_kernel_provider = retrieval_kernel_provider

    def should_precompute_query_embedding(self, query: str) -> bool:
        """Overlap embedding with FTS unless this cascade already has the vector."""
        provider = self._provider
        if provider is None:
            return False
        cache = current_recall_request_cache()
        return (
            cache is None
            or (id(provider), provider.fingerprint().key(), query)
            not in cache.query_vectors
        )

    async def embed_query(self, query: str) -> tuple[float, ...] | None:
        """Share only inference across requests. Search scopes and results stay local."""
        provider = self._provider
        if provider is None:
            return None
        key = (id(provider), provider.fingerprint().key(), query)
        cache = current_recall_request_cache()
        if cache is not None and (cached := cache.query_vectors.get(key)) is not None:
            return cached

        active = _active_queries.get(None)
        if active is None:
            active = _ActiveQueries()
            _active_queries.set(active)
        vector = await active.compute(provider, query, key)
        if cache is not None:
            cache.query_vectors[key] = vector
        return vector

    async def search(
        self,
        query: str,
        recall_filter: ContextRecallFilter,
        query_embedding: tuple[float, ...] | None,
    ) -> list[ContextSearchMatch]:
        """Search configured sources with one query embedding."""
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


def _query_vector(provider: EmbeddingProvider, query: str) -> tuple[float, ...]:
    """Validate before publishing an immutable vector to concurrent callers."""
    values = provider.embed_query(query)
    if len(values) != provider.dimensions:
        raise MemoryContextValidationError(
            "Embedding provider returned an unexpected dimension"
        )
    return tuple(values)
