"""Primary Context retrieval lane execution and bounded Hybrid fusion."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import replace

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.retrieval.planning.context_adaptive_retrieval_planner import (
    ContextRetrievalPlan,
)
from app.memory.application.retrieval.planning.context_query_planning import (
    context_query_variants,
)
from app.memory.application.retrieval.planning.context_retrieval_plan_resolution import (
    bounded_auto_hybrid_budgets,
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
        """Create one retrieval lane executor.

        Args:
            search_sources: Configured FTS sources.
            embedding_service: Vector retrieval collaborator.
            retrieval_kernel_provider: Rust-authoritative ranking/fusion provider.
        """
        self._search_sources = search_sources
        self._embedding_service = embedding_service
        self._retrieval_kernel_provider = retrieval_kernel_provider

    async def retrieve(
        self,
        query: str,
        effective: RagStrategy,
        limit: int,
        recall_filter: ContextRecallFilter,
        adaptive_plan: ContextRetrievalPlan | None,
    ) -> list[ContextSearchMatch]:
        """Run one resolved fixed retrieval lane.

        Args:
            query: Search query text.
            effective: Fixed retrieval strategy selected after planning/health checks.
            limit: Maximum final match count.
            recall_filter: Validated Context recall filters.
            adaptive_plan: Optional AUTO plan supplying bounded source budgets.

        Returns:
            Ranked Context matches from the effective retrieval strategy.

        Raises:
            ValueError: If RagStrategy.AUTO was not resolved prior to execution.
        """
        if effective is RagStrategy.AUTO:
            raise ValueError("AUTO must be resolved before retrieval lane execution")
        if effective is RagStrategy.FTS_ONLY:
            return await self._search_fts_sources(
                ContextFtsRecall(query=query, recall_filter=recall_filter),
            )
        if effective is RagStrategy.VECTOR_ONLY:
            return await self._embedding_service.search_vector(
                query=query,
                recall_filter=recall_filter,
            )
        return await self._retrieve_hybrid(
            query,
            limit,
            recall_filter,
            adaptive_plan,
        )

    async def _retrieve_hybrid(
        self,
        query: str,
        limit: int,
        recall_filter: ContextRecallFilter,
        adaptive_plan: ContextRetrievalPlan | None,
    ) -> list[ContextSearchMatch]:
        """Run bounded lexical/vector recall followed by Rust Hybrid fusion.

        Args:
            query: Search query text.
            limit: Maximum final match count.
            recall_filter: Validated Context recall filters.
            adaptive_plan: Optional AUTO plan supplying source budgets.

        Returns:
            Deterministically fused Hybrid matches.
        """
        native_limit = self._retrieval_kernel_provider.hybrid_candidate_limit(limit)
        fts_limit, vector_limit = bounded_auto_hybrid_budgets(
            adaptive_plan,
            native_limit,
            limit,
        )
        fts_filter = replace(recall_filter, limit=fts_limit)
        vector_filter = replace(recall_filter, limit=vector_limit)
        fts_recall = ContextFtsRecall(query=query, recall_filter=fts_filter)
        vector_recall = self._embedding_service.vector_recall
        query_embedding: tuple[float, ...] | None = None
        if (
            vector_recall is not None
            and vector_recall.should_precompute_query_embedding(query)
        ):
            embed_task = asyncio.create_task(vector_recall.embed_query(query))
            try:
                fts_matches = await self._search_fts_sources(fts_recall)
            except BaseException:
                embed_task.cancel()
                with suppress(BaseException):
                    await embed_task
                raise
            query_embedding = await embed_task
        else:
            fts_matches = await self._search_fts_sources(fts_recall)
        vector_matches = await self._embedding_service.search_vector(
            query=query,
            recall_filter=vector_filter,
            query_embedding=query_embedding,
        )
        return self._retrieval_kernel_provider.merge(
            fts_matches=fts_matches,
            vector_matches=vector_matches,
            limit=limit,
        )

    async def _search_fts_sources(
        self,
        recall: ContextFtsRecall,
    ) -> list[ContextSearchMatch]:
        """Search FTS sources using deterministic query variants in one batch per source.

        Args:
            recall: Validated FTS recall request.

        Returns:
            First non-empty variant ranked to the requested Context limit.
        """
        original_query = recall.original_query or recall.query
        if recall.queries:
            variants = recall.queries
        else:
            cache = current_recall_request_cache()
            if cache is not None:
                cached_variants = cache.query_variants.get(recall.query)
                if cached_variants is None:
                    cached_variants = context_query_variants(recall.query)
                    cache.query_variants[recall.query] = cached_variants
                variants = cached_variants
            else:
                variants = context_query_variants(recall.query)
        if not variants:
            return []
        batched_recall = ContextFtsRecall(
            query=variants[0],
            queries=variants,
            recall_filter=recall.recall_filter,
            original_query=original_query,
        )
        matches: list[ContextSearchMatch] = []
        for source in self._search_sources:
            matches.extend(await source.search_fts(batched_recall))
        return self._retrieval_kernel_provider.rank_best(
            matches,
            recall.recall_filter.limit,
        )
