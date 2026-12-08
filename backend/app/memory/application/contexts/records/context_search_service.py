"""Context search delivery, diagnostic responses and budgeted briefs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from app.memory.application.contexts.diagnostics.context_search_trace import (
    ContextSearchExplainResult,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_brief_stitching import (
    apply_brief_stitching,
    build_brief_recall_filter,
)
from app.memory.application.contexts.records.context_search_executor import (
    ContextSearchExecutor,
)
from app.memory.application.contexts.records.context_service_ports import (
    ContextRetrievalCanaryPort,
    ContextSearchDiagnosticsPort,
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.context_brief import (
    MAX_CONTEXT_BRIEF_BYTES,
    MAX_CONTEXTS_PER_BRIEF,
    build_context_brief,
)
from app.memory.application.retrieval.context_pack import select_pack_matches
from app.memory.application.retrieval.session_recovery import safe_session_rollback
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
)
from app.memory.domain.entities.context_read_models import ContextPack
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    MemoryFunction,
    RagStrategy,
)
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    IContextRetrievalKernelProvider,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.domain.repositories.contexts.context_sibling_chunk_reader import (
    IContextSiblingChunkReader,
)
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    IContextGraphCandidateExpansionProvider,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    IContextGraphSignalProvider,
)
from app.memory.domain.types.context_payload_types import ContextBriefPayload


class ContextSearchService(
    ContextRetrievalCanaryPort, ContextSearchDiagnosticsPort, ContextTemporalSearchPort
):
    """Deliver Context packs, explanations, readiness probes and derived briefs."""

    def __init__(
        self,
        search_sources: list[IContextSearchSource],
        embedding_service: ContextEmbeddingService,
        retrieval_kernel_provider: IContextRetrievalKernelProvider,
        graph_signal_provider: IContextGraphSignalProvider | None = None,
        graph_candidate_expansion_provider: IContextGraphCandidateExpansionProvider
        | None = None,
        sibling_chunk_reader: IContextSiblingChunkReader | None = None,
        session_rollback: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Create the Context search service.

        Args:
            search_sources: Configured FTS and vector recall sources.
            embedding_service: Vector recall and dependency health collaborator.
            retrieval_kernel_provider: Single authoritative retrieval-ranking provider.
            graph_signal_provider: Optional score-preserving graph evidence provider.
            graph_candidate_expansion_provider: Optional AUTO-only multi-hop graph expansion provider.
            sibling_chunk_reader: Optional fenced ±1 sibling chunk reader for brief stitching.
            session_rollback: Optional async rollback callback for failed optional DB stages.
        """
        self._embedding_service = embedding_service
        self._retrieval_kernel_provider = retrieval_kernel_provider
        self._sibling_chunk_reader = sibling_chunk_reader
        self._session_rollback = session_rollback
        self._executor = ContextSearchExecutor(
            search_sources=search_sources,
            embedding_service=embedding_service,
            retrieval_kernel_provider=retrieval_kernel_provider,
            graph_signal_provider=graph_signal_provider,
            graph_candidate_expansion_provider=graph_candidate_expansion_provider,
            session_rollback=session_rollback,
        )

    @property
    def retrieval_kernel_authority(self) -> str:
        """Return the retrieval-kernel runtime authority.

        Returns:
            Authority identifier reported by the injected compute provider.
        """
        return self._retrieval_kernel_provider.authority

    @property
    def embedding_fingerprint_key(self) -> str | None:
        """Return the active embedding pipeline fingerprint, when configured."""
        return self._embedding_service.embedding_fingerprint_key

    async def search(
        self,
        query: str,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 5,
        project: str | None = None,
        kind: ContextKind | None = None,
        include_scopes: list[ContextScope] | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None = None,
        prefer_memory_functions: list[MemoryFunction] | None = None,
    ) -> ContextPack:
        """Return a Context pack for one query without diagnostic instrumentation.

        Args:
            query: Search query text.
            strategy: Requested retrieval strategy.
            limit: Maximum matches.
            project: Optional project filter.
            kind: Optional Context kind filter.
            include_scopes: Optional recall scope filters.
            workspace_id: Optional workspace filter.
            agent_id: Optional agent filter.
            user_id: Optional user filter.
            session_id: Optional session filter.
            include_lifecycle_statuses: Optional administrative lifecycle filter.
            prefer_memory_functions: Optional soft functional-memory preference.

        Returns:
            Context pack containing retrieved matches and warnings.
        """
        result = await self._executor.execute(
            query=query,
            strategy=strategy,
            limit=limit,
            project=project,
            kind=kind,
            include_scopes=include_scopes,
            workspace_id=workspace_id,
            agent_id=agent_id,
            user_id=user_id,
            session_id=session_id,
            include_lifecycle_statuses=include_lifecycle_statuses,
            prefer_memory_functions=prefer_memory_functions,
            collect_trace=False,
        )
        return result.pack

    async def explain_search(
        self,
        query: str,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 5,
        project: str | None = None,
        kind: ContextKind | None = None,
        include_scopes: list[ContextScope] | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None = None,
        prefer_memory_functions: list[MemoryFunction] | None = None,
    ) -> ContextSearchExplainResult:
        """Run the same retrieval path while collecting bounded operator diagnostics.

        Args:
            query: Search query text.
            strategy: Requested retrieval strategy.
            limit: Maximum matches.
            project: Optional project filter.
            kind: Optional Context kind filter.
            include_scopes: Optional recall scope filters.
            workspace_id: Optional workspace filter.
            agent_id: Optional agent filter.
            user_id: Optional user filter.
            session_id: Optional session filter.
            include_lifecycle_statuses: Optional administrative lifecycle filter.
            prefer_memory_functions: Optional soft functional-memory preference.

        Returns:
            Normal Context pack paired with execution diagnostics.
        """
        execution = await self._executor.execute(
            query=query,
            strategy=strategy,
            limit=limit,
            project=project,
            kind=kind,
            include_scopes=include_scopes,
            workspace_id=workspace_id,
            agent_id=agent_id,
            user_id=user_id,
            session_id=session_id,
            include_lifecycle_statuses=include_lifecycle_statuses,
            prefer_memory_functions=prefer_memory_functions,
            collect_trace=True,
        )
        if execution.trace is None:
            raise RuntimeError("CONTEXT_SEARCH_TRACE_UNAVAILABLE")
        return ContextSearchExplainResult(pack=execution.pack, trace=execution.trace)

    async def context_brief(
        self,
        query: str,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 5,
        project: str | None = None,
        kind: ContextKind | None = None,
        include_scopes: list[ContextScope] | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None = None,
        prefer_memory_functions: list[MemoryFunction] | None = None,
        byte_budget: int = MAX_CONTEXT_BRIEF_BYTES,
        record_budget: int = MAX_CONTEXTS_PER_BRIEF,
        previously_delivered: Sequence[tuple[str, str]] = (),
    ) -> ContextBriefPayload:
        """Run the normal search path and derive a budgeted delivery brief.

        The brief is a read-only projection of the same matches that feed the
        Context Pack; it never writes anything, so brief reads cannot grow the
        durable change log. Repetition suppression is caller-driven via
        ``(context_id, content_hash)`` pairs observed by earlier deliveries.

        Args:
            query: Search query text shared with the retrieval call.
            strategy: Requested retrieval strategy.
            limit: Maximum matches retrieved.
            project: Optional project filter.
            kind: Optional Context kind filter.
            include_scopes: Optional recall scope filters.
            workspace_id: Optional workspace filter.
            agent_id: Optional agent filter.
            user_id: Optional user filter.
            session_id: Optional session filter.
            include_lifecycle_statuses: Optional administrative lifecycle filter.
            prefer_memory_functions: Optional soft functional-memory preference.
            byte_budget: Maximum rendered utf-8 byte count.
            record_budget: Maximum number of delivered context entries.
            previously_delivered: ``(context_id, content_hash)`` pairs already
                delivered to the same consumer by earlier briefs.

        Returns:
            Identity-free brief payload with exact byte accounting.

        Raises:
            MemoryContextBriefBudgetError: When the budgets cannot deliver any
                candidate entry or the serialized payload exceeds its cap.
        """
        use_current_filter = not include_lifecycle_statuses
        pack = await self.search(
            query=query,
            strategy=strategy,
            limit=limit,
            project=project,
            kind=kind,
            include_scopes=include_scopes,
            workspace_id=workspace_id,
            agent_id=agent_id,
            user_id=user_id,
            session_id=session_id,
            include_lifecycle_statuses=include_lifecycle_statuses,
            prefer_memory_functions=prefer_memory_functions,
        )
        if use_current_filter:
            temporal_service = MemoryTemporalRecallService(self)
            temporal_request = MemoryTemporalRecallRequest(
                query=query,
                mode=MemoryTemporalRecallMode.CURRENT,
                strategy=strategy,
                limit=limit,
                project=project,
                kind=kind,
                include_scopes=tuple(include_scopes or ()),
                workspace_id=workspace_id,
                agent_id=agent_id,
                user_id=user_id,
                session_id=session_id,
            )
            temporal_pack = await temporal_service.apply_view(pack, temporal_request)
            backfill_limit = min(max(limit, 1) * 3, 100)
            if (
                len(temporal_pack.matches) < len(pack.matches)
                and backfill_limit > limit
            ):
                backfill_pack = await self.search(
                    query=query,
                    strategy=strategy,
                    limit=backfill_limit,
                    project=project,
                    kind=kind,
                    include_scopes=include_scopes,
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    user_id=user_id,
                    session_id=session_id,
                    include_lifecycle_statuses=include_lifecycle_statuses,
                    prefer_memory_functions=prefer_memory_functions,
                )
                temporal_pack = await temporal_service.apply_view(
                    backfill_pack,
                    temporal_request,
                )
            matches = [item.match for item in temporal_pack.matches]
        else:
            matches = list(pack.matches)

        selected = select_pack_matches(matches)
        suppression_hashes: dict[str, frozenset[str]] | None = None
        if (
            self._sibling_chunk_reader is not None
            and selected
            and byte_budget > 0
            and record_budget > 0
        ):
            recall_filter = build_brief_recall_filter(
                limit=limit,
                project=project,
                kind=kind,
                include_scopes=include_scopes,
                workspace_id=workspace_id,
                agent_id=agent_id,
                user_id=user_id,
                session_id=session_id,
                include_lifecycle_statuses=include_lifecycle_statuses,
            )
            try:
                neighbors_by_chunk_id = (
                    await self._sibling_chunk_reader.fetch_sibling_chunks(
                        selected,
                        recall_filter,
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                await safe_session_rollback(self._session_rollback)
                neighbors_by_chunk_id = {}
            selected, suppression_hashes = apply_brief_stitching(
                selected=selected,
                neighbors_by_chunk_id=neighbors_by_chunk_id,
                previously_delivered=previously_delivered,
                retrieval_kernel_provider=self._retrieval_kernel_provider,
                byte_budget=byte_budget,
                record_budget=record_budget,
            )

        return build_context_brief(
            query=query,
            matches=selected,
            byte_budget=byte_budget,
            record_budget=record_budget,
            previously_delivered=previously_delivered,
            suppression_hashes_by_context_id=suppression_hashes,
        )

    async def readiness_canary(
        self,
        query: str,
        strategy: RagStrategy,
        limit: int,
    ) -> ContextPack:
        """Execute a bounded readiness probe through the normal search path.

        Args:
            query: Bounded readiness query text.
            strategy: Retrieval lane that must execute without fallback.
            limit: Maximum matches requested by the canary.

        Returns:
            Context pack produced by the normal search path.
        """
        return await self.search(query=query, strategy=strategy, limit=limit)
