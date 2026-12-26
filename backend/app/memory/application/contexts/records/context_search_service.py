"""Context search delivery, diagnostic responses and budgeted briefs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from functools import partial

from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_brief_stitching import (
    apply_brief_stitching,
)
from app.memory.application.contexts.records.context_search_executor import (
    ContextSearchExecutor,
    build_context_recall_filter,
)
from app.memory.application.contexts.records.context_service_ports import (
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.context_brief import (
    MAX_CONTEXT_BRIEF_BYTES,
    MAX_CONTEXTS_PER_BRIEF,
    build_context_brief,
)
from app.memory.application.retrieval.context_pack import select_pack_matches
from app.memory.application.retrieval.recall.recall_request_cache import (
    recall_request_cache_scope,
)
from app.memory.application.retrieval.session_recovery import safe_session_rollback
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
    temporal_candidate_limit,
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


class ContextSearchService(ContextTemporalSearchPort):
    """Deliver Context packs and derived briefs."""

    def __init__(
        self,
        search_sources: list[IContextSearchSource],
        embedding_service: ContextEmbeddingService,
        retrieval_kernel_provider: IContextRetrievalKernelProvider,
        graph_signal_provider: IContextGraphSignalProvider,
        graph_candidate_expansion_provider: IContextGraphCandidateExpansionProvider,
        sibling_chunk_reader: IContextSiblingChunkReader,
        session_rollback: Callable[[], Awaitable[None]],
    ) -> None:
        """Create the Context search service.

        Args:
            graph_candidate_expansion_provider: Required AUTO-only multi-hop graph expansion provider.
            sibling_chunk_reader: Required fenced ±1 sibling chunk reader for brief stitching.
            session_rollback: Required async rollback callback for failed optional DB stages.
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
        """Return the retrieval-kernel runtime authority."""
        return self._retrieval_kernel_provider.authority

    @property
    def embedding_fingerprint_key(self) -> str | None:
        """Return the active embedding pipeline fingerprint, when configured."""
        return self._embedding_service.embedding_fingerprint_key

    async def search(
        self,
        query: str,
        *,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 5,
        project: str | None,
        kind: ContextKind | None,
        include_scopes: list[ContextScope] | None,
        workspace_id: str | None,
        agent_id: str | None,
        user_id: str | None,
        session_id: str | None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None,
        prefer_memory_functions: list[MemoryFunction] | None,
        include_daily_compacts: bool = False,
        created_after: datetime | None,
        created_before: datetime | None,
        report_period: str | None = None,
        include_vector_candidates: bool = False,
        known_at: datetime | None = None,
        entity: str | None = None,
    ) -> ContextPack:
        """Return a Context pack for one query.

        Args:
            created_after: Inclusive lower bound on note creation time.
            created_before: Exclusive upper bound on note creation time.
        """
        return await self._executor.execute(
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
            include_daily_compacts=include_daily_compacts,
            created_after=created_after,
            created_before=created_before,
            report_period=report_period,
            include_vector_candidates=include_vector_candidates,
            known_at=known_at,
            entity=entity,
        )

    async def context_brief(
        self,
        query: str,
        *,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 5,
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
        report_period: str | None = None,
        byte_budget: int = MAX_CONTEXT_BRIEF_BYTES,
        record_budget: int = MAX_CONTEXTS_PER_BRIEF,
        previously_delivered: Sequence[tuple[str, str]] = (),
        include_daily_compacts: bool = False,
        entity: str | None = None,
    ) -> ContextBriefPayload:
        """Run the normal search path and derive a read-only budgeted delivery brief.

        Args:
            query: Search query text shared with the retrieval call.
            byte_budget: Maximum rendered utf-8 byte count.
            previously_delivered: ``(context_id, content_hash)`` pairs already
                delivered to the same consumer by earlier briefs.
            created_after: Inclusive lower bound on note creation time.
            created_before: Exclusive upper bound on note creation time.

        Raises:
            MemoryContextBriefBudgetError: When the budgets cannot deliver any
                candidate entry or the serialized payload exceeds its cap.
        """
        search = partial(
            self.search,
            query=query,
            strategy=strategy,
            project=project,
            kind=kind,
            include_scopes=include_scopes,
            workspace_id=workspace_id,
            agent_id=agent_id,
            user_id=user_id,
            session_id=session_id,
            include_lifecycle_statuses=include_lifecycle_statuses,
            prefer_memory_functions=prefer_memory_functions,
            include_daily_compacts=include_daily_compacts,
            created_after=created_after,
            created_before=created_before,
            report_period=report_period,
            entity=entity,
        )
        with recall_request_cache_scope():
            pack = await search(limit=limit)
            if not include_lifecycle_statuses:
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
                    as_of=None,
                    known_at=None,
                )
                temporal_pack = await temporal_service.apply_view(
                    pack,
                    temporal_request,
                )
                backfill_limit = temporal_candidate_limit(limit)
                if (
                    len(temporal_pack.matches) < len(pack.matches)
                    and backfill_limit > limit
                ):
                    backfill_pack = await search(limit=backfill_limit)
                    temporal_pack = await temporal_service.apply_view(
                        backfill_pack,
                        temporal_request,
                    )
                matches = [item.match for item in temporal_pack.matches]
            else:
                matches = list(pack.matches)

        selected = select_pack_matches(matches)
        suppression_hashes: dict[str, frozenset[str]] | None = None
        if selected and byte_budget > 0 and record_budget > 0:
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
                entity=entity,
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
