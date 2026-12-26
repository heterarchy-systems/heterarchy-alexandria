"""Compose Context retrieval owners sharing one engine and maintenance lease."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.memory.application.contexts.embedding.context_embedding_health_service import (
    RecallHealthTtlCache,
)
from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
    ContextEmbeddingMaintenanceService,
)
from app.memory.application.contexts.embedding.context_embedding_reindex_service import (
    ContextEmbeddingBatchTransaction,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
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
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


@dataclass(frozen=True, slots=True)
class ContextRetrievalRuntime:
    """Related owners with the same embedding state, source objects and lease."""

    embedding: ContextEmbeddingService
    search: ContextSearchService
    maintenance: ContextEmbeddingMaintenanceService


@dataclass(frozen=True, slots=True)
class MaintenanceEmbeddingRuntime:
    """Lean embedding-only runtime for background maintenance workers."""

    embedding: ContextEmbeddingService
    maintenance: ContextEmbeddingMaintenanceService


def create_maintenance_embedding_runtime(
    search_sources: Sequence[IContextSearchSource],
    retrieval_kernel_provider: IContextRetrievalKernelProvider,
    index_maintenance_coordinator: IndexMaintenanceCoordinator,
    embedding_batch_transaction: ContextEmbeddingBatchTransaction,
    embedding_provider: EmbeddingProvider | None,
    vector_retrieval_enabled: bool,
    health_cache: RecallHealthTtlCache,
) -> MaintenanceEmbeddingRuntime:
    """Build a lean embedding/reindex graph without search or graph collaborators.

    Args:
        embedding_batch_transaction: Required transaction boundary per index batch.
        embedding_provider: Explicit embedding model, or None when FTS-only.
        health_cache: Shared monotonic TTL cache for recall health probes.

    Returns:
        Embedding and maintenance owners sharing the same source graph.
    """
    sources = list(search_sources)
    embedding = ContextEmbeddingService(
        provider=embedding_provider,
        vector_retrieval_enabled=vector_retrieval_enabled,
        search_sources=sources,
        retrieval_kernel_provider=retrieval_kernel_provider,
        batch_transaction=embedding_batch_transaction,
        health_cache=health_cache,
    )
    maintenance = ContextEmbeddingMaintenanceService(
        embedding_service=embedding,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    return MaintenanceEmbeddingRuntime(embedding=embedding, maintenance=maintenance)


def create_context_retrieval_runtime(
    search_sources: Sequence[IContextSearchSource],
    retrieval_kernel_provider: IContextRetrievalKernelProvider,
    graph_signal_provider: IContextGraphSignalProvider,
    graph_candidate_expansion_provider: IContextGraphCandidateExpansionProvider,
    index_maintenance_coordinator: IndexMaintenanceCoordinator,
    embedding_batch_transaction: ContextEmbeddingBatchTransaction,
    sibling_chunk_reader: IContextSiblingChunkReader,
    session_rollback: Callable[[], Awaitable[None]],
    embedding_provider: EmbeddingProvider | None,
    vector_retrieval_enabled: bool,
    health_cache: RecallHealthTtlCache,
) -> ContextRetrievalRuntime:
    """Build one request-owned retrieval graph from resolved dependencies.

    Args:
        embedding_batch_transaction: Required transaction boundary per index batch.
        sibling_chunk_reader: Required fenced ±1 sibling chunk reader for brief stitching.
        session_rollback: Required async rollback callback for failed optional DB stages.
        embedding_provider: Explicit embedding model shared by all retrieval lanes, or None when FTS-only.
        health_cache: Shared monotonic TTL cache for recall health probes.

    Returns:
        Search, embedding and maintenance owners sharing the same source graph.
    """
    sources = list(search_sources)
    embedding = ContextEmbeddingService(
        provider=embedding_provider,
        vector_retrieval_enabled=vector_retrieval_enabled,
        search_sources=sources,
        retrieval_kernel_provider=retrieval_kernel_provider,
        batch_transaction=embedding_batch_transaction,
        health_cache=health_cache,
    )
    search = ContextSearchService(
        search_sources=sources,
        embedding_service=embedding,
        retrieval_kernel_provider=retrieval_kernel_provider,
        graph_signal_provider=graph_signal_provider,
        graph_candidate_expansion_provider=graph_candidate_expansion_provider,
        sibling_chunk_reader=sibling_chunk_reader,
        session_rollback=session_rollback,
    )
    maintenance = ContextEmbeddingMaintenanceService(
        embedding_service=embedding,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    return ContextRetrievalRuntime(
        embedding=embedding, search=search, maintenance=maintenance
    )
