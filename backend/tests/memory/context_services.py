"""Compose real Context owners for memory tests."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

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
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    IContextGraphCandidateExpansionProvider,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    IContextGraphSignalProvider,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_search_source import (
    SqlAlchemyObsidianContextSearchSource,
)
from app.platform.composition.memory import create_context_retrieval_runtime
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


@dataclass(frozen=True, slots=True)
class ContextTestServices:
    """Expose the actual Context owners used by a test's composition."""

    retrieval: ContextSearchService
    maintenance: ContextEmbeddingMaintenanceService
    embedding: ContextEmbeddingService


def create_context_services(
    session: AsyncSession,
    retrieval_kernel_provider: IContextRetrievalKernelProvider,
    embedding_provider: EmbeddingProvider | None = None,
    vector_retrieval_enabled: bool = False,
    search_sources: Sequence[IContextSearchSource] | None = None,
    graph_signal_provider: IContextGraphSignalProvider | None = None,
    graph_candidate_expansion_provider: IContextGraphCandidateExpansionProvider
    | None = None,
    index_maintenance_coordinator: IndexMaintenanceCoordinator | None = None,
    embedding_batch_transaction: ContextEmbeddingBatchTransaction | None = None,
) -> ContextTestServices:
    """Compose test-owned Context collaborators from production owners.

    Args:
        session: Request-scoped database session.
        retrieval_kernel_provider: Deterministic Context retrieval provider.
        embedding_provider: Optional embedding model.
        vector_retrieval_enabled: Whether vector recall is configured.
        search_sources: Ordered retrieval sources; defaults to the Obsidian source.
        graph_signal_provider: Optional graph signal collaborator.
        graph_candidate_expansion_provider: Optional graph expansion collaborator.
        index_maintenance_coordinator: Optional shared maintenance coordinator.
        embedding_batch_transaction: Optional per-batch transaction boundary.

    Returns:
        Actual retrieval, maintenance and embedding owners.
    """
    runtime = create_context_retrieval_runtime(
        search_sources=(
            [SqlAlchemyObsidianContextSearchSource(session=session)]
            if search_sources is None
            else search_sources
        ),
        retrieval_kernel_provider=retrieval_kernel_provider,
        embedding_provider=embedding_provider,
        vector_retrieval_enabled=vector_retrieval_enabled,
        graph_signal_provider=graph_signal_provider,
        graph_candidate_expansion_provider=graph_candidate_expansion_provider,
        index_maintenance_coordinator=index_maintenance_coordinator,
        embedding_batch_transaction=embedding_batch_transaction,
    )
    return ContextTestServices(
        retrieval=runtime.search,
        maintenance=runtime.maintenance,
        embedding=runtime.embedding,
    )
