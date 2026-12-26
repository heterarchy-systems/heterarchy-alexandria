"""Primary Context retrieval lane execution and bounded Hybrid fusion."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import replace

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.retrieval.planning.context_query_planning import (
    context_query_variants,
)
from app.memory.application.retrieval.recall.recall_request_cache import (
    current_recall_request_cache,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextFtsRecall,
    ContextRecallFilter,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import RagStrategy
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    IContextRetrievalKernelProvider,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)


class ContextRetrievalLaneExecutor:
    """Execute fixed FTS/vector lanes and Rust-authoritative Hybrid fusion."""

    def __init__(
        self,
        search_sources: list[IContextSearchSource],
        embedding_service: ContextEmbeddingService,
        retrieval_kernel_provider: IContextRetrievalKernelProvider,
    ) -> None:
        self._search_sources = search_sources
        self._embedding_service = embedding_service
        self._retrieval_kernel_provider = retrieval_kernel_provider

    async def title_matches(
        self,
        query: str,
        recall_filter: ContextRecallFilter,
    ) -> list[ContextSearchMatch]:
        """Resolve title equality without probing the embedding service or expanding aliases."""
        title = query.strip()
        if len(title) > 255:
            return []
        recall = ContextFtsRecall(
            query=title,
            recall_filter=recall_filter,
            original_query=title,
            title_only=True,
        )
        matches: list[ContextSearchMatch] = []
        for source in self._search_sources:
            matches.extend(
                match for match in await source.search_fts(recall) if match.title_match
            )
        return matches

    async def retrieve(
        self,
        query: str,
        effective: RagStrategy,
        recall_filter: ContextRecallFilter,
    ) -> list[ContextSearchMatch]:
        """Run one resolved fixed retrieval lane.

        Args:
            effective: Fixed retrieval strategy selected after planning/health checks.

        Raises:
            ValueError: If RagStrategy.AUTO was not resolved prior to execution.
        """
        if effective is RagStrategy.AUTO:
            raise ValueError("AUTO must be resolved before retrieval lane execution")
        if effective is RagStrategy.FTS_ONLY:
            return await self._search_fts_sources(
                query=query, recall_filter=recall_filter
            )
        if effective is RagStrategy.VECTOR_ONLY:
            return await self._embedding_service.search_vector(
                query=query,
                recall_filter=recall_filter,
                query_embedding=None,
            )
        return await self._retrieve_hybrid(query=query, recall_filter=recall_filter)

    async def _retrieve_hybrid(
        self,
        query: str,
        recall_filter: ContextRecallFilter,
    ) -> list[ContextSearchMatch]:
        """Share the Rust kernel's bounded candidate budget across both lanes."""
        limit = recall_filter.limit
        candidates = replace(
            recall_filter,
            limit=self._retrieval_kernel_provider.hybrid_candidate_limit(limit),
        )
        vector_recall = self._embedding_service.vector_recall
        query_embedding: tuple[float, ...] | None = None
        if (
            vector_recall is not None
            and vector_recall.should_precompute_query_embedding(query)
        ):
            embed_task = asyncio.create_task(vector_recall.embed_query(query))
            try:
                fts_matches = await self._search_fts_sources(
                    query=query, recall_filter=candidates
                )
            except BaseException:
                embed_task.cancel()
                with suppress(BaseException):
                    await embed_task
                raise
            query_embedding = await embed_task
        else:
            fts_matches = await self._search_fts_sources(
                query=query, recall_filter=candidates
            )
        vector_matches = await self._embedding_service.search_vector(
            query=query,
            recall_filter=candidates,
            query_embedding=query_embedding,
        )
        return self._retrieval_kernel_provider.merge(
            fts_matches=fts_matches,
            vector_matches=vector_matches,
            limit=limit,
        )

    async def _search_fts_sources(
        self,
        query: str,
        recall_filter: ContextRecallFilter,
    ) -> list[ContextSearchMatch]:
        """Search all lexical variants in a single batch per source."""
        cache = current_recall_request_cache()
        variants = cache.query_variants.get(query) if cache is not None else None
        if variants is None:
            variants = context_query_variants(query)
            if cache is not None:
                cache.query_variants[query] = variants
        if not variants:
            return []
        recall = ContextFtsRecall(
            query=variants[0],
            queries=variants,
            recall_filter=recall_filter,
            original_query=query,
        )
        matches: list[ContextSearchMatch] = []
        for source in self._search_sources:
            matches.extend(await source.search_fts(recall))
        return self._retrieval_kernel_provider.rank_best(matches, recall_filter.limit)
