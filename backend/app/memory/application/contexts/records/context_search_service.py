"""Context search delivery, diagnostic responses and budgeted briefs."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace

from app.memory.application.contexts.diagnostics.context_search_trace import (
    ContextSearchExplainResult,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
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
from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    validated_scope_identity,
)
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextPack,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    MemoryFunction,
    RagStrategy,
)
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    ContextStitchCandidateInput,
    IContextRetrievalKernelProvider,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.domain.repositories.contexts.context_sibling_chunk_reader import (
    ContextChunkNeighbors,
    IContextSiblingChunkReader,
)
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    IContextGraphCandidateExpansionProvider,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    IContextGraphSignalProvider,
)
from app.memory.domain.types.context_payload_types import ContextBriefPayload
from app.shared.types.types_convert_utils import enum_value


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
            recall_filter = _build_brief_recall_filter(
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
            selected, suppression_hashes = _apply_brief_stitching(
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


def _build_brief_recall_filter(
    *,
    limit: int,
    project: str | None,
    kind: ContextKind | None,
    include_scopes: list[ContextScope] | None,
    workspace_id: str | None,
    agent_id: str | None,
    user_id: str | None,
    session_id: str | None,
    include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None,
) -> ContextRecallFilter:
    """Reconstruct the validated recall filter matching ``ContextSearchExecutor``."""
    resolved_kind = (
        enum_value(value=kind, enum_type=ContextKind, field_name="kind")
        if kind is not None
        else None
    )
    resolved_scopes = [
        enum_value(value=scope, enum_type=ContextScope, field_name="include_scopes")
        for scope in (include_scopes or [])
    ]
    if not resolved_scopes:
        resolved_scopes = (
            [ContextScope.GLOBAL]
            if project is None
            else [ContextScope.PROJECT, ContextScope.GLOBAL]
        )
    resolved_lifecycle: tuple[ContextRecallLifecycleStatus, ...] | None = None
    if include_lifecycle_statuses:
        resolved_lifecycle = tuple(
            enum_value(
                value=status,
                enum_type=ContextRecallLifecycleStatus,
                field_name="include_lifecycle_statuses",
            )
            for status in include_lifecycle_statuses
        )
    scope_filter = validated_scope_identity(
        include_scopes=tuple(resolved_scopes),
        project=project,
        workspace_id=workspace_id,
        agent_id=agent_id,
        user_id=user_id,
        session_id=session_id,
    )
    return ContextRecallFilter(
        limit=limit,
        kind=resolved_kind,
        scope_identity=scope_filter,
        lifecycle_statuses=resolved_lifecycle,
    )


def _apply_brief_stitching(
    *,
    selected: list[ContextSearchMatch],
    neighbors_by_chunk_id: dict[str, ContextChunkNeighbors],
    previously_delivered: Sequence[tuple[str, str]],
    retrieval_kernel_provider: IContextRetrievalKernelProvider,
    byte_budget: int,
    record_budget: int,
) -> tuple[list[ContextSearchMatch], dict[str, frozenset[str]]]:
    """Plan and assemble ±1 stitched chunks for unsuppressed brief candidates."""
    delivered_hashes = dict(previously_delivered)
    suppression_hashes: dict[str, frozenset[str]] = {}
    unsuppressed_indices: list[int] = []
    stitch_inputs: list[ContextStitchCandidateInput] = []

    for index, match in enumerate(selected):
        neighbors = neighbors_by_chunk_id.get(match.chunk.id)
        prev_chunk = neighbors.prev_chunk if neighbors is not None else None
        next_chunk = neighbors.next_chunk if neighbors is not None else None
        valid_hashes = _valid_suppression_hashes(
            seed=match.chunk,
            prev_chunk=prev_chunk,
            next_chunk=next_chunk,
        )
        suppression_hashes[match.context.id] = valid_hashes
        previous_hash = delivered_hashes.get(match.context.id)
        if (
            previous_hash is not None
            and not previous_hash.startswith("partial:")
            and previous_hash in valid_hashes
        ):
            continue
        unsuppressed_indices.append(index)
        stitch_inputs.append(
            ContextStitchCandidateInput(
                seed_bytes=len(match.chunk.content.encode("utf-8")),
                prev_bytes=(
                    len(prev_chunk.content.encode("utf-8"))
                    if prev_chunk is not None
                    else None
                ),
                next_bytes=(
                    len(next_chunk.content.encode("utf-8"))
                    if next_chunk is not None
                    else None
                ),
                prev_same_heading=_same_section_heading(prev_chunk, match.chunk),
                next_same_heading=_same_section_heading(next_chunk, match.chunk),
            )
        )

    if not stitch_inputs or not any(
        item.prev_bytes is not None or item.next_bytes is not None
        for item in stitch_inputs
    ):
        return selected, suppression_hashes

    plans = retrieval_kernel_provider.plan_stitched_chunks(
        stitch_inputs,
        byte_budget=byte_budget,
        record_budget=record_budget,
        max_chunks_per_context=3,
        max_context_byte_share_pct=40,
    )
    updated = list(selected)
    for match_index, plan in zip(unsuppressed_indices, plans, strict=True):
        if not plan.include_seed or (not plan.include_prev and not plan.include_next):
            continue
        match = updated[match_index]
        neighbors = neighbors_by_chunk_id.get(match.chunk.id)
        if neighbors is None:
            continue
        ordered_chunks = [
            chunk
            for chunk in (
                neighbors.prev_chunk if plan.include_prev else None,
                match.chunk,
                neighbors.next_chunk if plan.include_next else None,
            )
            if chunk is not None
        ]
        if len(ordered_chunks) <= 1:
            continue
        stitched_content = _stitch_ordered_chunks(ordered_chunks)
        stitched_hash = _composite_chunk_hash(ordered_chunks)
        updated[match_index] = replace(
            match,
            chunk=replace(
                match.chunk,
                content=stitched_content,
                content_hash=stitched_hash,
                token_count=sum(chunk.token_count for chunk in ordered_chunks),
            ),
        )
    return updated, suppression_hashes


def _valid_suppression_hashes(
    *,
    seed: ContextChunkRecord,
    prev_chunk: ContextChunkRecord | None,
    next_chunk: ContextChunkRecord | None,
) -> frozenset[str]:
    """Return every full (non-partial) hash equivalent to one seed and its neighbors."""
    hashes = {seed.content_hash}
    if prev_chunk is not None:
        hashes.add(_composite_chunk_hash((prev_chunk, seed)))
    if next_chunk is not None:
        hashes.add(_composite_chunk_hash((seed, next_chunk)))
    if prev_chunk is not None and next_chunk is not None:
        hashes.add(_composite_chunk_hash((prev_chunk, seed, next_chunk)))
    return frozenset(hashes)


def _composite_chunk_hash(chunks: Sequence[ContextChunkRecord]) -> str:
    """Compute the deterministic composite hash across ordered stitched chunks."""
    if len(chunks) == 1:
        return chunks[0].content_hash
    joined = ":".join(chunk.content_hash for chunk in chunks).encode("utf-8")
    return hashlib.sha256(joined).hexdigest()


def _same_section_heading(
    neighbor: ContextChunkRecord | None,
    seed: ContextChunkRecord,
) -> bool:
    """Return whether an existing neighbor belongs to the same heading section as seed."""
    if neighbor is None:
        return False
    return (neighbor.heading or "").strip() == (seed.heading or "").strip()


def _stitch_ordered_chunks(chunks: Sequence[ContextChunkRecord]) -> str:
    """Join ascending sibling chunks with heading transitions only when needed."""
    parts: list[str] = []
    previous: ContextChunkRecord | None = None
    for chunk in chunks:
        heading = (chunk.heading or "").strip()
        prev_heading = (previous.heading or "").strip() if previous is not None else ""
        if (
            previous is not None
            and heading
            and heading != prev_heading
            and not chunk.content.lstrip().startswith("#")
        ):
            parts.append(f"## {heading}\n{chunk.content}")
        else:
            parts.append(chunk.content)
        previous = chunk
    return "\n\n".join(parts)
