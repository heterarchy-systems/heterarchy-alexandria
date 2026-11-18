"""Compose Context retrieval owners sharing one engine and maintenance lease."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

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
from app.memory.application.integration.obsidian_canonical_context_gateway import (
    ObsidianCanonicalContextGateway,
)
from app.memory.application.reconciliation.runtime.obsidian_memory_canonical_mutation_gateway import (
    ObsidianMemoryCanonicalMutationGateway,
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
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    IContextGraphCandidateExpansionProvider,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    IContextGraphSignalProvider,
)
from app.platform.composition.obsidian import ObsidianRuntime
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


@dataclass(frozen=True, slots=True)
class ContextRetrievalRuntime:
    """Related owners with the same embedding state, source objects and lease."""

    embedding: ContextEmbeddingService
    search: ContextSearchService
    maintenance: ContextEmbeddingMaintenanceService


def create_context_retrieval_runtime(
    repository: IContextSearchSource,
    retrieval_kernel_provider: IContextRetrievalKernelProvider,
    embedding_provider: EmbeddingProvider | None = None,
    vector_retrieval_enabled: bool = False,
    extra_search_sources: Sequence[IContextSearchSource] | None = None,
    graph_signal_provider: IContextGraphSignalProvider | None = None,
    graph_candidate_expansion_provider: IContextGraphCandidateExpansionProvider
    | None = None,
    index_maintenance_coordinator: IndexMaintenanceCoordinator | None = None,
    embedding_batch_transaction: ContextEmbeddingBatchTransaction | None = None,
) -> ContextRetrievalRuntime:
    """Build one request-owned retrieval graph from resolved dependencies.

    Args:
        repository: SQL Context search source bound to the current session.
        retrieval_kernel_provider: Authoritative deterministic retrieval provider.
        embedding_provider: Optional embedding model shared by all retrieval lanes.
        vector_retrieval_enabled: Whether embedding/vector retrieval is enabled.
        extra_search_sources: Ordered additional canonical Context sources.
        graph_signal_provider: Optional score-preserving graph signal provider.
        graph_candidate_expansion_provider: Optional AUTO graph expansion provider.
        index_maintenance_coordinator: Shared maintenance operation coordinator.
        embedding_batch_transaction: Optional transaction boundary per index batch.

    Returns:
        Search, embedding and maintenance owners sharing the same source graph.
    """
    search_sources = [repository, *(extra_search_sources or ())]
    coordinator = index_maintenance_coordinator or IndexMaintenanceCoordinator()
    embedding = ContextEmbeddingService(
        provider=embedding_provider,
        vector_retrieval_enabled=vector_retrieval_enabled,
        search_sources=search_sources,
        retrieval_kernel_provider=retrieval_kernel_provider,
        batch_transaction=embedding_batch_transaction,
    )
    search = ContextSearchService(
        search_sources=search_sources,
        embedding_service=embedding,
        retrieval_kernel_provider=retrieval_kernel_provider,
        graph_signal_provider=graph_signal_provider,
        graph_candidate_expansion_provider=graph_candidate_expansion_provider,
    )
    maintenance = ContextEmbeddingMaintenanceService(
        embedding_service=embedding,
        search_service=search,
        index_maintenance_coordinator=coordinator,
    )
    return ContextRetrievalRuntime(
        embedding=embedding, search=search, maintenance=maintenance
    )


def create_obsidian_canonical_context_gateway(
    obsidian_runtime: ObsidianRuntime,
) -> ObsidianCanonicalContextGateway:
    """Bind canonical Context reads and lifecycle changes from one source graph.

    Args:
        obsidian_runtime: Fresh Obsidian source graph in the current session.

    Returns:
        Gateway using the graph's actual reader and lifecycle owner.
    """
    return ObsidianCanonicalContextGateway(
        reader=obsidian_runtime.notes.reader,
        context_lifecycle=obsidian_runtime.context_lifecycle,
    )


def create_obsidian_memory_canonical_mutation_gateway(
    obsidian_runtime: ObsidianRuntime,
) -> ObsidianMemoryCanonicalMutationGateway:
    """Bind reconciliation writes to the current canonical source owners.

    Args:
        obsidian_runtime: Fresh Obsidian source graph in the current session.

    Returns:
        Gateway with explicit read, save and Context lifecycle capabilities.
    """
    return ObsidianMemoryCanonicalMutationGateway(
        reader=obsidian_runtime.notes.reader,
        save_note=obsidian_runtime.notes.save_note,
        context_lifecycle=obsidian_runtime.context_lifecycle,
    )
