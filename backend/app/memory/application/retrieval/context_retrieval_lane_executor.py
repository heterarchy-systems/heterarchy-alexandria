"""Primary Context retrieval lane execution and bounded Hybrid fusion."""

from __future__ import annotations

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
        fts_matches = await self._search_fts_sources(
            ContextFtsRecall(query=query, recall_filter=fts_filter),
        )
        vector_matches = await self._embedding_service.search_vector(
            query=query,
            recall_filter=vector_filter,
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
        """Search FTS sources using deterministic query variants.

        Args:
            recall: Validated FTS recall request.

        Returns:
            First non-empty variant ranked to the requested Context limit.
        """
        original_query = recall.original_query or recall.query
        cache = current_recall_request_cache()
        if cache is not None:
            variants = cache.query_variants.get(recall.query)
            if variants is None:
                variants = context_query_variants(recall.query)
                cache.query_variants[recall.query] = variants
        else:
            variants = context_query_variants(recall.query)
        for query_variant in variants:
            variant_matches: list[ContextSearchMatch] = []
            variant_recall = ContextFtsRecall(
                query=query_variant,
                recall_filter=recall.recall_filter,
                original_query=original_query,
            )
            for source in self._search_sources:
                variant_matches.extend(await source.search_fts(variant_recall))
            ranked_variant = self._retrieval_kernel_provider.rank_best(
                variant_matches,
                recall.recall_filter.limit,
            )
            if ranked_variant:
                return ranked_variant
        return []
