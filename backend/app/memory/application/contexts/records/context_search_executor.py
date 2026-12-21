"""Context retrieval execution, graph enrichment and pack policy."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.retrieval.context_pack import build_context_pack
from app.memory.application.retrieval.context_retrieval_lane_executor import (
    ContextRetrievalLaneExecutor,
)
from app.memory.application.retrieval.planning.context_memory_function_preference import (
    prefer_memory_function_matches,
    validated_memory_functions,
)
from app.memory.application.retrieval.planning.context_retrieval_plan_resolution import (
    resolve_context_retrieval_execution,
)
from app.memory.application.retrieval.planning.context_scope_filter import (
    filter_context_matches,
)
from app.memory.application.retrieval.planning.context_temporal_preference import (
    prefer_current_temporal_matches,
)
from app.memory.application.retrieval.recall.recall_request_cache import (
    cached_scope_identity,
)
from app.memory.application.retrieval.session_recovery import safe_session_rollback
from app.memory.domain.contracts.context_recall_contracts import ContextRecallFilter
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
        graph_signal_provider: IContextGraphSignalProvider | None = None,
        graph_candidate_expansion_provider: IContextGraphCandidateExpansionProvider
        | None = None,
        session_rollback: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Create the Context search executor.

        Args:
            search_sources: Configured FTS and vector recall sources.
            embedding_service: Vector recall and dependency health collaborator.
            retrieval_kernel_provider: Single authoritative retrieval-ranking provider.
            graph_signal_provider: Optional score-preserving graph evidence provider.
            graph_candidate_expansion_provider: Optional AUTO-only multi-hop graph expansion provider.
            session_rollback: Optional async rollback callback for failed optional DB stages.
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
        render_pack: bool = True,
        include_daily_compacts: bool = False,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
    ) -> ContextPack:
        """Execute the shared Context retrieval pipeline.

        Args:
            query: Search query text.
            strategy: Requested retrieval strategy.
            limit: Maximum final match count.
            project: Optional project filter.
            kind: Optional Context kind filter.
            include_scopes: Optional recall scopes.
            workspace_id: Optional workspace identity.
            agent_id: Optional agent identity.
            user_id: Optional user identity.
            session_id: Optional session identity.
            include_lifecycle_statuses: Optional administrative lifecycle filters.
            prefer_memory_functions: Optional soft functional-memory preference.
            render_pack: Whether to render markdown ``context_pack`` text.
            include_daily_compacts: Whether daily temporal compacts are recallable.
            created_after: Inclusive lower bound on note creation time.
            created_before: Exclusive upper bound on note creation time.

        Returns:
            Retrieved and ranked Context pack with warnings and rendered pack text.

        Raises:
            MemoryContextValidationError: If query or scope identity validation fails.
        """
        if not query.strip():
            raise MemoryContextValidationError("query is required")
        strategy = enum_value(
            value=strategy, enum_type=RagStrategy, field_name="strategy"
        )
        if kind is not None:
            kind = enum_value(value=kind, enum_type=ContextKind, field_name="kind")
        include_scopes = [
            enum_value(value=scope, enum_type=ContextScope, field_name="include_scopes")
            for scope in (include_scopes or [])
        ]
        if not include_scopes:
            include_scopes = (
                [ContextScope.GLOBAL]
                if project is None
                else [ContextScope.PROJECT, ContextScope.GLOBAL]
            )
        if include_lifecycle_statuses is not None:
            include_lifecycle_statuses = [
                enum_value(
                    value=lifecycle_status,
                    enum_type=ContextRecallLifecycleStatus,
                    field_name="include_lifecycle_statuses",
                )
                for lifecycle_status in include_lifecycle_statuses
            ]
            if not include_lifecycle_statuses:
                include_lifecycle_statuses = None
        prefer_memory_functions = validated_memory_functions(prefer_memory_functions)
        selection = resolve_context_retrieval_execution(
            query=query,
            requested_strategy=strategy,
            limit=limit,
            preferred_memory_functions=prefer_memory_functions,
        )
        effective = selection.strategy
        prefer_memory_functions = list(selection.preferred_memory_functions)
        try:
            scope_filter = cached_scope_identity(
                include_scopes=tuple(include_scopes),
                project=project,
                workspace_id=workspace_id,
                agent_id=agent_id,
                user_id=user_id,
                session_id=session_id,
            )
        except ValueError as exc:
            raise MemoryContextValidationError(str(exc)) from exc
        recall_filter = ContextRecallFilter(
            limit=limit,
            kind=kind,
            scope_identity=scope_filter,
            lifecycle_statuses=(
                None
                if include_lifecycle_statuses is None
                else tuple(include_lifecycle_statuses)
            ),
            include_daily_compacts=include_daily_compacts,
            created_after=created_after,
            created_before=created_before,
        )
        warnings: list[str] = []
        if effective is not RagStrategy.FTS_ONLY:
            health = await self._embedding_service.recall_health()
            warnings.extend(health.warnings)
            if (
                effective is RagStrategy.HYBRID
                and health.default_strategy is RagStrategy.FTS_ONLY
            ):
                effective = RagStrategy.FTS_ONLY
                warnings.append("Vector retrieval degraded; using FTS_ONLY.")
            if effective is RagStrategy.VECTOR_ONLY and (
                health.vector is not RagHealthState.HEALTHY
                or health.embedding is not RagHealthState.HEALTHY
            ):
                effective = RagStrategy.FTS_ONLY
                warnings.append(
                    "VECTOR_ONLY requested but vector dependencies are degraded; "
                    "using FTS_ONLY."
                )
        matches = await self._lane_executor.retrieve(
            query=query,
            effective=effective,
            limit=limit,
            recall_filter=recall_filter,
            adaptive_plan=selection.adaptive_plan,
        )
        matches = filter_context_matches(matches=matches, scope_filter=scope_filter)
        if (
            selection.adaptive_plan is not None
            and selection.adaptive_plan.graph_enabled
            and self._graph_candidate_expansion_provider is not None
        ):
            try:
                expansion = await self._graph_candidate_expansion_provider.expand(
                    query=query,
                    matches=matches,
                    recall_filter=recall_filter,
                    limit=limit,
                    graph_depth=selection.adaptive_plan.graph_depth,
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
            else:
                matches = list(expansion.matches)
                warnings.extend(expansion.warnings)
        if selection.graph_enabled and self._graph_signal_provider is not None:
            primary_matches = matches
            try:
                graph_result = await self._graph_signal_provider.enrich(matches)
            # The optional provider is a recovery boundary: adapter failures must
            # degrade to sanitized diagnostics without changing primary recall.
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await safe_session_rollback(self._session_rollback)
                warnings.append(
                    "Graph context lane unavailable "
                    f"[GRAPH_CONTEXT_UNAVAILABLE; {_exception_class_name(exc)}]; "
                    "primary Context recall preserved."
                )
            else:
                candidate_matches = list(graph_result.matches)
                if _preserves_primary_ranking(
                    primary=primary_matches, enriched=candidate_matches
                ):
                    matches = candidate_matches
                    warnings.extend(graph_result.warnings)
                else:
                    warnings.append(
                        "Graph context lane returned invalid ranking; "
                        "primary Context recall preserved."
                    )
        matches = prefer_current_temporal_matches(
            matches=matches, enabled=selection.temporal_current_preference
        )
        matches = prefer_memory_function_matches(
            matches=matches, preferred=prefer_memory_functions
        )
        rendered_pack = (
            build_context_pack(query=query, matches=matches) if render_pack else ""
        )
        return ContextPack(
            query=query,
            strategy=strategy,
            effective_strategy=effective,
            warnings=tuple(warnings),
            recall_scopes=tuple(include_scopes),
            matches=tuple(matches),
            context_pack=rendered_pack,
        )


def _preserves_primary_ranking(
    primary: list[ContextSearchMatch],
    enriched: list[ContextSearchMatch],
) -> bool:
    """Return whether graph enrichment preserved primary retrieval ranking.

    Args:
        primary: Primary matches before graph enrichment.
        enriched: Candidate graph-enriched matches.

    Returns:
        Whether Context, chunk, and score ordering is unchanged.
    """
    return [
        (
            match.context,
            match.chunk,
            match.score,
            match.fts_score,
            match.vector_score,
            match.graph_score,
        )
        for match in primary
    ] == [
        (
            match.context,
            match.chunk,
            match.score,
            match.fts_score,
            match.vector_score,
            match.graph_score,
        )
        for match in enriched
    ]


def _exception_class_name(exc: Exception) -> str:
    """Return a bounded, secret-free exception class name.

    Args:
        exc: Caught exception instance.

    Returns:
        Exception class name truncated to at most 80 characters.
    """
    return exc.__class__.__name__[:80]
