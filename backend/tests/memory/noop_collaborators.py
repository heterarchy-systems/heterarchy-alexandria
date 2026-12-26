"""Explicit no-op collaborator stubs for isolated memory unit tests."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from app.memory.application.contexts.embedding.context_embedding_reindex_service import (
    ContextEmbeddingBatchTransaction,
)
from app.memory.domain.contracts.context_contracts import ContextChunkEmbeddingUpdate
from app.memory.domain.contracts.context_recall_contracts import (
    ContextFtsRecall,
    ContextRecallFilter,
    ContextVectorRecall,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextEmbeddingSourceStatus,
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import (
    ContextContentFormat,
    ContextImportance,
    ContextKind,
    ContextScope,
    ContextSourceType,
    ContextStorageStatus,
    RagHealthState,
)
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.memory.domain.repositories.contexts.context_sibling_chunk_reader import (
    ContextChunkNeighbors,
    IContextSiblingChunkReader,
)
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    ContextGraphCandidateExpansionResult,
    IContextGraphCandidateExpansionProvider,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    ContextGraphEnrichmentResult,
    IContextGraphSignalProvider,
)
from app.memory.domain.types.context_payload_types import ContextMetadataPayload
from app.shared.types.extra_types import JSONObject

DEFAULT_TEST_TIMESTAMP = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def make_context_match(
    context_id: str,
    *,
    kind: ContextKind = ContextKind.HANDOFF,
    title: str | None = None,
    summary: str = "contract summary",
    content: str = "## Goal\nDeterministic contract evidence.",
    project: str | None = "alexandria",
    scope: ContextScope | None = None,
    importance: ContextImportance = ContextImportance.HIGH,
    score: float = 0.5,
    fts_score: float | None = None,
    set_fts_score: bool = False,
    vector_score: float | None = None,
    chunk_index: int = 0,
    heading: str = "Goal",
    content_hash: str | None = None,
    metadata: ContextMetadataPayload | None = None,
    replace_metadata: bool = False,
    always_suffix_chunk: bool = False,
    timestamp: datetime = DEFAULT_TEST_TIMESTAMP,
) -> ContextSearchMatch:
    """Build a ContextSearchMatch fixture with sensible defaults for unit tests."""
    resolved_scope = scope or (ContextScope.PROJECT if project else ContextScope.GLOBAL)
    if replace_metadata and metadata is not None:
        context_metadata = ContextMetadataPayload(metadata)
    else:
        context_metadata = ContextMetadataPayload(canonical_context_id=context_id)
        if metadata is not None:
            context_metadata.update(metadata)
    context = ContextRecord(
        id=context_id,
        kind=kind,
        title=title or f"Title {context_id}",
        summary=summary,
        content=content,
        content_format=ContextContentFormat.MARKDOWN,
        project=project,
        scope=resolved_scope,
        workspace_id=None,
        agent_id=None,
        user_id=None,
        session_id=None,
        visibility=resolved_scope,
        source_agent="test",
        source_type=ContextSourceType.AGENT,
        importance=importance,
        tags=(),
        status=ContextStorageStatus.SAVED,
        quality_score=100,
        warnings=(),
        restore_prompt=None,
        context_metadata=context_metadata,
        created_at=timestamp,
        updated_at=timestamp,
        last_accessed_at=None,
        expires_at=None,
        archived_at=None,
        access_count=0,
        is_archived=False,
        memory_function=None,
    )
    chunk_suffix = f"-{chunk_index}" if (always_suffix_chunk or chunk_index) else ""
    chunk = ContextChunkRecord(
        id=f"chunk-{context_id}{chunk_suffix}",
        context_id=context_id,
        chunk_index=chunk_index,
        heading=heading,
        content=content,
        token_count=max(1, len(content.split())),
        content_hash=content_hash or f"hash-{context_id}{chunk_suffix}",
        chunk_metadata=ContextMetadataPayload(),
        created_at=timestamp,
    )
    return ContextSearchMatch(
        context=context,
        chunk=chunk,
        score=score,
        fts_score=fts_score if set_fts_score else score,
        vector_score=vector_score,
        why_retrieved="test evidence",
        graph_score=None,
    )


class StubContextSearchSource(IContextSearchSource):
    """Default no-op IContextSearchSource base for isolated memory unit tests."""

    def __init__(self, matches: Sequence[ContextSearchMatch] = ()) -> None:
        self._matches = list(matches)
        self.fts_limits: list[int] = []

    async def search_fts(self, recall: ContextFtsRecall) -> list[ContextSearchMatch]:
        self.fts_limits.append(recall.recall_filter.limit)
        return self._matches[: recall.recall_filter.limit]

    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        del recall
        return []

    async def chunks_missing_embeddings(
        self,
        *,
        fingerprint_key: str,
        limit: int,
        force: bool = False,
    ) -> list[ContextChunkRecord]:
        del fingerprint_key, limit, force
        return []

    async def update_chunk_embeddings(
        self, updates: Sequence[ContextChunkEmbeddingUpdate]
    ) -> int:
        return len(updates)

    async def embedding_index_status(
        self,
        *,
        fingerprint_key: str,
    ) -> RagHealthState:
        del fingerprint_key
        return RagHealthState.HEALTHY

    async def embedding_source_status(
        self,
        *,
        fingerprint_key: str,
        current_fingerprint: JSONObject,
    ) -> ContextEmbeddingSourceStatus:
        del fingerprint_key, current_fingerprint
        raise AssertionError("unused")


async def noop_session_rollback() -> None:
    """Explicit no-op rollback for pure unit tests without a SQLAlchemy session."""


class NoopContextEmbeddingBatchTransaction(ContextEmbeddingBatchTransaction):
    """No-op batch transaction for isolated unit tests."""

    async def release_read_transaction(self) -> None:
        return None

    async def commit_embedding_updates(self) -> None:
        return None


class NoopGraphSignalProvider(IContextGraphSignalProvider):
    """Pass-through graph signal provider for isolated unit tests."""

    async def enrich(
        self,
        matches: list[ContextSearchMatch],
    ) -> ContextGraphEnrichmentResult:
        return ContextGraphEnrichmentResult(matches=tuple(matches))


class NoopGraphCandidateExpansionProvider(IContextGraphCandidateExpansionProvider):
    """Pass-through graph expansion provider for isolated unit tests."""

    async def expand(
        self,
        query: str,
        matches: list[ContextSearchMatch],
        recall_filter: ContextRecallFilter,
        limit: int,
        graph_depth: int,
    ) -> ContextGraphCandidateExpansionResult:
        del query, recall_filter, graph_depth
        return ContextGraphCandidateExpansionResult(matches=tuple(matches[:limit]))


class NoopSiblingChunkReader(IContextSiblingChunkReader):
    """Empty sibling-chunk reader for isolated unit tests."""

    async def fetch_sibling_chunks(
        self,
        matches: Sequence[ContextSearchMatch],
        recall_filter: ContextRecallFilter,
    ) -> dict[str, ContextChunkNeighbors]:
        del matches, recall_filter
        return {}
