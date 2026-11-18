"""Compose real Context owners for memory tests."""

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
from app.memory.application.contexts.records.context_record_lifecycle_service import (
    ContextRecordLifecycleService,
)
from app.memory.application.contexts.records.context_record_query_service import (
    ContextRecordQueryService,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.domain.repositories.contexts.canonical_context_repository import (
    ICanonicalContextRepository,
)
from app.memory.domain.repositories.contexts.context_repository import (
    IContextRepository,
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
from app.platform.composition.memory import create_context_retrieval_runtime
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


@dataclass(frozen=True, slots=True)
class ContextTestServices:
    """Expose the actual Context owners used by a test's composition."""

    queries: ContextRecordQueryService
    lifecycle: ContextRecordLifecycleService
    retrieval: ContextSearchService
    maintenance: ContextEmbeddingMaintenanceService
    embedding: ContextEmbeddingService


def create_context_services(
    repository: IContextRepository,
    retrieval_kernel_provider: IContextRetrievalKernelProvider,
    embedding_provider: EmbeddingProvider | None = None,
    vector_retrieval_enabled: bool = False,
    extra_search_sources: Sequence[IContextSearchSource] | None = None,
    canonical_context_repository: ICanonicalContextRepository | None = None,
    graph_signal_provider: IContextGraphSignalProvider | None = None,
    graph_candidate_expansion_provider: IContextGraphCandidateExpansionProvider
    | None = None,
    index_maintenance_coordinator: IndexMaintenanceCoordinator | None = None,
    embedding_batch_transaction: ContextEmbeddingBatchTransaction | None = None,
) -> ContextTestServices:
    """Compose test-owned Context collaborators from production owners.

    Args:
        repository: Request-scoped SQL Context repository.
        retrieval_kernel_provider: Deterministic Context retrieval provider.
        embedding_provider: Optional embedding model.
        vector_retrieval_enabled: Whether vector recall is configured.
        extra_search_sources: Additional ordered Context retrieval sources.
        canonical_context_repository: Optional canonical Markdown repository.
        graph_signal_provider: Optional graph signal collaborator.
        graph_candidate_expansion_provider: Optional graph expansion collaborator.
        index_maintenance_coordinator: Optional shared maintenance coordinator.
        embedding_batch_transaction: Optional per-batch transaction boundary.

    Returns:
        Actual query, lifecycle, retrieval, maintenance and embedding owners.
    """
    runtime = create_context_retrieval_runtime(
        repository=repository,
        retrieval_kernel_provider=retrieval_kernel_provider,
        embedding_provider=embedding_provider,
        vector_retrieval_enabled=vector_retrieval_enabled,
        extra_search_sources=extra_search_sources,
        graph_signal_provider=graph_signal_provider,
        graph_candidate_expansion_provider=graph_candidate_expansion_provider,
        index_maintenance_coordinator=index_maintenance_coordinator,
        embedding_batch_transaction=embedding_batch_transaction,
    )
    return ContextTestServices(
        queries=ContextRecordQueryService(
            repository=repository,
            canonical_repository=canonical_context_repository,
        ),
        lifecycle=ContextRecordLifecycleService(
            repository=repository,
            canonical_repository=canonical_context_repository,
        ),
        retrieval=runtime.search,
        maintenance=runtime.maintenance,
        embedding=runtime.embedding,
    )
