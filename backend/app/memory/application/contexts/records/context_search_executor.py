"""Context retrieval execution, graph enrichment and pack policy."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.retrieval.context_retrieval_lane_executor import (
    ContextRetrievalLaneExecutor,
)
from app.memory.application.retrieval.planning.context_memory_function_preference import (
    prefer_memory_function_matches,
    validated_memory_functions,
)
from app.memory.application.retrieval.planning.context_scope_filter import (
    filter_context_matches,
)
from app.memory.application.retrieval.recall.recall_request_cache import (
    cached_scope_identity,
)
from app.memory.application.retrieval.session_recovery import safe_session_rollback
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    AMBIGUOUS_TITLE,
    context_is_current,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    project_less_scope_boundary,
)
from app.memory.domain.entities.context_read_models import (
    ContextPack,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    MemoryFunction,
    RagHealthState,
    RagStrategy,
)
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    IContextRetrievalKernelProvider,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    IContextGraphCandidateExpansionProvider,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    IContextGraphSignalProvider,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.types.types_convert_utils import enum_value


class ContextSearchExecutor:
    """Execute Context retrieval, optional graph enrichment, and pack construction."""

    def __init__(
        self,
        search_sources: list[IContextSearchSource],
        embedding_service: ContextEmbeddingService,
        retrieval_kernel_provider: IContextRetrievalKernelProvider,
        graph_signal_provider: IContextGraphSignalProvider,
        graph_candidate_expansion_provider: IContextGraphCandidateExpansionProvider,
        session_rollback: Callable[[], Awaitable[None]],
    ) -> None:
        """Create the Context search executor.

        Args:
            graph_candidate_expansion_provider: Required AUTO-only multi-hop graph expansion provider.
            session_rollback: Required async rollback callback for failed optional DB stages.
        """
        self._embedding_service = embedding_service
        self._lane_executor = ContextRetrievalLaneExecutor(
            search_sources=search_sources,
            embedding_service=embedding_service,
            retrieval_kernel_provider=retrieval_kernel_provider,
        )
        self._graph_signal_provider = graph_signal_provider
        self._graph_candidate_expansion_provider = graph_candidate_expansion_provider
        self._session_rollback = session_rollback

    async def execute(
        self,
        query: str,
        strategy: RagStrategy,
        limit: int,
        project: str | None,
        kind: ContextKind | None,
        include_scopes: list[ContextScope] | None,
        workspace_id: str | None,
        agent_id: str | None,
        user_id: str | None,
        session_id: str | None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None,
        prefer_memory_functions: list[MemoryFunction] | None,
        created_after: datetime | None,
        created_before: datetime | None,
        include_daily_compacts: bool,
        report_period: str | None = None,
        include_vector_candidates: bool = False,
        known_at: datetime | None = None,
        entity: str | None = None,
    ) -> ContextPack:
        """Execute the shared Context retrieval pipeline.

        Args:
            created_after: Inclusive lower bound on note creation time.
            created_before: Exclusive upper bound on note creation time.

        Raises:
            MemoryContextValidationError: If query or scope identity validation fails.
        """
        if not query.strip():
            raise MemoryContextValidationError("query is required")
        strategy = enum_value(
            value=strategy, enum_type=RagStrategy, field_name="strategy"
        )
        prefer_memory_functions = validated_memory_functions(prefer_memory_functions)
        requested = RagStrategy.HYBRID if strategy is RagStrategy.AUTO else strategy
        recall_filter = build_context_recall_filter(
            limit=limit,
            project=project,
            kind=kind,
            include_scopes=include_scopes,
            workspace_id=workspace_id,
            agent_id=agent_id,
            user_id=user_id,
            session_id=session_id,
            include_lifecycle_statuses=include_lifecycle_statuses,
            include_daily_compacts=include_daily_compacts,
            created_after=created_after,
            created_before=created_before,
            report_period=report_period,
            include_vector_candidates=include_vector_candidates,
            known_at=known_at,
            entity=entity,
        )
        warnings: list[str] = []
        if requested is RagStrategy.TITLE_ONLY or (
            strategy is RagStrategy.HYBRID and not recall_filter.lifecycle_statuses
        ):
            titles = await self._lane_executor.title_matches(
                query=query, recall_filter=recall_filter
            )
            titles = filter_context_matches(
                matches=titles, scope_filter=recall_filter.scope_identity
            )
            if titles and not recall_filter.lifecycle_statuses:
                titles = [m for m in titles if context_is_current(m.context)]
            if titles or requested is RagStrategy.TITLE_ONLY:
                truncated = len(titles) > limit or any(
                    match.score == 0 for match in titles
                )
                if len(titles) > 1 or truncated:
                    warnings.append(AMBIGUOUS_TITLE)
                    titles = [replace(match, score=0.0) for match in titles]
                return ContextPack(
                    query=query,
                    strategy=strategy,
                    effective_strategy=RagStrategy.TITLE_ONLY,
                    warnings=tuple(warnings),
                    recall_scopes=recall_filter.scope_identity.include_scopes,
                    matches=tuple(titles[:limit]),
                    title_candidates_truncated=truncated,
                )
        effective = await self._available_strategy(requested, warnings)
        matches = await self._lane_executor.retrieve(
            query=query,
            effective=effective,
            recall_filter=recall_filter,
        )
        matches = filter_context_matches(
            matches=matches, scope_filter=recall_filter.scope_identity
        )
        if strategy is RagStrategy.AUTO:
            matches = [match for match in matches if context_is_current(match.context)]
            if matches:
                matches = await self._expand_graph(
                    query=query,
                    matches=matches,
                    recall_filter=recall_filter,
                    warnings=warnings,
                )
                matches = await self._enrich_graph(matches, warnings)
        return ContextPack(
            query=query,
            strategy=strategy,
            effective_strategy=effective,
            warnings=tuple(warnings),
            recall_scopes=tuple(recall_filter.scope_identity.include_scopes),
            matches=tuple(
                prefer_memory_function_matches(
                    matches=matches, preferred=prefer_memory_functions
                )
            ),
        )

    async def _available_strategy(
        self, requested: RagStrategy, warnings: list[str]
    ) -> RagStrategy:
        """Fall back to FTS when the vector dependencies cannot serve the request."""
        if requested is RagStrategy.FTS_ONLY:
            return requested
        health = await self._embedding_service.recall_health()
        warnings.extend(health.warnings)
        if (
            requested is RagStrategy.HYBRID
            and health.default_strategy is RagStrategy.FTS_ONLY
        ):
            warnings.append("Vector retrieval degraded; using FTS_ONLY.")
            return RagStrategy.FTS_ONLY
        if requested is RagStrategy.VECTOR_ONLY and (
            health.vector is not RagHealthState.HEALTHY
            or health.embedding is not RagHealthState.HEALTHY
        ):
            warnings.append(
                "VECTOR_ONLY requested but vector dependencies are degraded; "
                "using FTS_ONLY."
            )
            return RagStrategy.FTS_ONLY
        return requested

    async def _expand_graph(
        self,
        query: str,
        matches: list[ContextSearchMatch],
        recall_filter: ContextRecallFilter,
        warnings: list[str],
    ) -> list[ContextSearchMatch]:
        """Add multi-hop candidates; a provider failure keeps primary recall."""
        try:
            expansion = await self._graph_candidate_expansion_provider.expand(
                query=query,
                matches=matches,
                recall_filter=recall_filter,
                limit=recall_filter.limit,
                graph_depth=2,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await safe_session_rollback(self._session_rollback)
            warnings.append(
                "Graph multi-hop expansion unavailable "
                f"[GRAPH_EXPANSION_UNAVAILABLE; {_exception_class_name(exc)}]; "
                "primary Context recall preserved."
            )
            return matches
        warnings.extend(expansion.warnings)
        return list(expansion.matches)

    async def _enrich_graph(
        self, matches: list[ContextSearchMatch], warnings: list[str]
    ) -> list[ContextSearchMatch]:
        """Attach graph evidence, rejecting any result that changes the ranking."""
        try:
            graph_result = await self._graph_signal_provider.enrich(matches)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await safe_session_rollback(self._session_rollback)
            warnings.append(
                "Graph context lane unavailable "
                f"[GRAPH_CONTEXT_UNAVAILABLE; {_exception_class_name(exc)}]; "
                "primary Context recall preserved."
            )
            return matches
        enriched = list(graph_result.matches)
        if not _preserves_primary_ranking(primary=matches, enriched=enriched):
            warnings.append(
                "Graph context lane returned invalid ranking; "
                "primary Context recall preserved."
            )
            return matches
        warnings.extend(graph_result.warnings)
        return enriched


def build_context_recall_filter(
    limit: int,
    project: str | None,
    kind: ContextKind | None,
    include_scopes: list[ContextScope] | None,
    workspace_id: str | None,
    agent_id: str | None,
    user_id: str | None,
    session_id: str | None,
    include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None,
    include_daily_compacts: bool,
    created_after: datetime | None,
    created_before: datetime | None,
    report_period: str | None,
    include_vector_candidates: bool = False,
    known_at: datetime | None = None,
    entity: str | None = None,
) -> ContextRecallFilter:
    """Normalize raw recall filters and validate their scope identity.

    Raises:
        MemoryContextValidationError: If scope identity validation fails.
    """
    scopes = [
        enum_value(value=scope, enum_type=ContextScope, field_name="include_scopes")
        for scope in (include_scopes or ())
    ] or [ContextScope.PROJECT, ContextScope.GLOBAL]
    lifecycle_statuses = tuple(
        enum_value(
            value=status,
            enum_type=ContextRecallLifecycleStatus,
            field_name="include_lifecycle_statuses",
        )
        for status in (include_lifecycle_statuses or ())
    )
    try:
        scope_identity = project_less_scope_boundary(
            scopes,
            project,
            lambda allowed: cached_scope_identity(
                include_scopes=allowed,
                project=project,
                workspace_id=workspace_id,
                agent_id=agent_id,
                user_id=user_id,
                session_id=session_id,
            ),
        )
    except ValueError as exc:
        raise MemoryContextValidationError(str(exc)) from exc
    return ContextRecallFilter(
        limit=limit,
        kind=(
            None
            if kind is None
            else enum_value(value=kind, enum_type=ContextKind, field_name="kind")
        ),
        scope_identity=scope_identity,
        lifecycle_statuses=lifecycle_statuses or None,
        include_daily_compacts=include_daily_compacts,
        created_after=created_after,
        created_before=created_before,
        report_period=report_period,
        include_vector_candidates=include_vector_candidates,
        known_at=known_at,
        entity=entity,
    )


def _preserves_primary_ranking(
    primary: list[ContextSearchMatch],
    enriched: list[ContextSearchMatch],
) -> bool:
    """Return whether graph enrichment preserved primary retrieval ranking.

    Args:
        primary: Primary matches before graph enrichment.
    """
    return len(primary) == len(enriched) and all(
        left.context == right.context
        and left.chunk == right.chunk
        and left.score == right.score
        and left.fts_score == right.fts_score
        and left.vector_score == right.vector_score
        and left.graph_score == right.graph_score
        for left, right in zip(primary, enriched, strict=True)
    )


def _exception_class_name(exc: Exception) -> str:
    """Return a bounded, secret-free exception class name.

    Returns:
        Exception class name truncated to at most 80 characters.
    """
    return exc.__class__.__name__[:80]
