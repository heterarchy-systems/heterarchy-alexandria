"""Dependency-injector container for memory bounded context."""

from __future__ import annotations

from dependency_injector import containers, providers
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.application.contexts.embedding.context_embedding_health_service import (
    RecallHealthTtlCache,
)
from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
    ContextEmbeddingMaintenanceService,
)
from app.memory.application.contexts.embedding.context_embedding_service import (
    ContextEmbeddingService,
)
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.contexts.records.project_memory_review import (
    ProjectMemoryReview,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.application.memory_compacts.review.memory_compact_source_gateway import (
    CanonicalMemoryCompactSourceReader,
)
from app.memory.application.retrieval.embeddings.embedding_factory import (
    create_embedding_provider,
)
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.infrastructure.context_embedding_batch_transaction import (
    SqlAlchemyContextEmbeddingBatchTransaction,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_sibling_chunk_reader import (
    ObsidianContextSiblingChunkReader,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_memory_review import (
    ObsidianMemoryReview,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_revision_store import (
    ObsidianRevisionStore,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_search_source import (
    SqlAlchemyObsidianContextSearchSource,
)
from app.memory.infrastructure.repositories.memory_compact_repository import (
    ObsidianMemoryCompactRepository,
)
from app.memory.infrastructure.repositories.memory_compacts.memory_compact_freshness_reader import (
    SqlAlchemyMemoryCompactFreshnessReader,
)
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.application.service.vault.obsidian_vault_inventory_service import (
    ObsidianVaultInventoryService,
)
from app.obsidian.domain.policies.obsidian_source_scan_policy import (
    DEFAULT_SOURCE_SCAN_LIMIT,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.memory import (
    ContextRetrievalRuntime,
    MaintenanceEmbeddingRuntime,
    create_context_retrieval_runtime,
    create_maintenance_embedding_runtime,
)
from app.platform.config.memory_config import (
    EmbeddingConfig,
    EmbeddingModelArtifactConfig,
)
from app.platform.config.vault_config import VaultConfig
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


def _runtime_search_service(runtime: ContextRetrievalRuntime) -> ContextSearchService:
    """Expose the search service bound to a composed retrieval runtime."""
    return runtime.search


def _runtime_maintenance_service(
    runtime: ContextRetrievalRuntime | MaintenanceEmbeddingRuntime,
) -> ContextEmbeddingMaintenanceService:
    """Expose the maintenance service bound to a composed retrieval runtime."""
    return runtime.maintenance


def _runtime_embedding_service(
    runtime: ContextRetrievalRuntime,
) -> ContextEmbeddingService:
    """Expose the embedding service bound to a composed retrieval runtime."""
    return runtime.embedding


class MaintenanceMemoryContainer(containers.DeclarativeContainer):
    """Lean embedding/reindex-only container with zero graph collaborators."""

    db_session = providers.Dependency(instance_of=AsyncSession)
    embedding_config = providers.Dependency(instance_of=EmbeddingConfig)
    index_maintenance_coordinator = providers.Dependency(
        instance_of=IndexMaintenanceCoordinator
    )
    embedding_model_artifact_config = providers.Singleton(EmbeddingModelArtifactConfig)
    embedding_provider = providers.Singleton(
        create_embedding_provider,
        vector_enabled=embedding_config.provided.rag_vector_enabled,
        provider_name=embedding_config.provided.rag_embedding_provider,
        model_name=embedding_config.provided.rag_embedding_model,
        dimensions=embedding_config.provided.rag_embedding_dimensions,
        cache_dir=embedding_config.provided.rag_embedding_cache_dir,
        threads=embedding_config.provided.rag_embedding_threads,
        artifact_config_factory=embedding_model_artifact_config.provider,
    )
    obsidian_context_search_source = providers.Factory(
        SqlAlchemyObsidianContextSearchSource,
        session=db_session,
    )
    retrieval_kernel_provider = providers.Singleton(
        create_native_context_retrieval_kernel_provider
    )
    context_embedding_batch_transaction = providers.Factory(
        SqlAlchemyContextEmbeddingBatchTransaction,
        session=db_session,
    )
    recall_health_cache = providers.Dependency(instance_of=RecallHealthTtlCache)
    maintenance_runtime = providers.Factory(
        create_maintenance_embedding_runtime,
        search_sources=providers.List(obsidian_context_search_source),
        retrieval_kernel_provider=retrieval_kernel_provider,
        index_maintenance_coordinator=index_maintenance_coordinator,
        embedding_batch_transaction=context_embedding_batch_transaction,
        embedding_provider=embedding_provider,
        vector_retrieval_enabled=embedding_config.provided.rag_vector_enabled,
        health_cache=recall_health_cache,
    )
    context_maintenance_service = providers.Factory(
        _runtime_maintenance_service,
        runtime=maintenance_runtime,
    )


class MemoryContainer(containers.DeclarativeContainer):
    """Container for scoped memory/context-vault components."""

    db_session = providers.Dependency(instance_of=AsyncSession)
    embedding_config = providers.Dependency(instance_of=EmbeddingConfig)
    vault_config = providers.Dependency(instance_of=VaultConfig)
    graph_signal_provider = providers.Dependency()
    graph_candidate_expansion_provider = providers.Dependency()
    index_maintenance_coordinator = providers.Dependency(
        instance_of=IndexMaintenanceCoordinator
    )
    embedding_model_artifact_config = providers.Singleton(EmbeddingModelArtifactConfig)
    embedding_provider = providers.Singleton(
        create_embedding_provider,
        vector_enabled=embedding_config.provided.rag_vector_enabled,
        provider_name=embedding_config.provided.rag_embedding_provider,
        model_name=embedding_config.provided.rag_embedding_model,
        dimensions=embedding_config.provided.rag_embedding_dimensions,
        cache_dir=embedding_config.provided.rag_embedding_cache_dir,
        threads=embedding_config.provided.rag_embedding_threads,
        artifact_config_factory=embedding_model_artifact_config.provider,
    )
    obsidian_context_search_source = providers.Factory(
        SqlAlchemyObsidianContextSearchSource,
        session=db_session,
    )
    obsidian_sibling_chunk_reader = providers.Factory(
        ObsidianContextSiblingChunkReader,
        session=db_session,
    )
    retrieval_kernel_provider = providers.Singleton(
        create_native_context_retrieval_kernel_provider
    )
    context_embedding_batch_transaction = providers.Factory(
        SqlAlchemyContextEmbeddingBatchTransaction,
        session=db_session,
    )
    obsidian_vault_config_store = providers.Singleton(
        ObsidianVaultConfigStore,
        default_vault_path=vault_config.provided.obsidian_vault_path,
        default_alexandria_root=vault_config.provided.alexandria_obsidian_root,
        config_path=vault_config.provided.obsidian_vault_config_path,
    )
    obsidian_index_repo = providers.Factory(
        create_obsidian_index_repositories,
        session=db_session,
    )
    obsidian_vault_inventory_service = providers.Factory(
        ObsidianVaultInventoryService,
        vault_config_store=obsidian_vault_config_store,
    )
    note_reader = providers.Factory(
        ObsidianNoteReader,
        repository=obsidian_index_repo.provided.notes,
        vault_config_store=obsidian_vault_config_store,
        source_snapshot=obsidian_vault_inventory_service.provided.source_snapshot,
        source_scan_limit=DEFAULT_SOURCE_SCAN_LIMIT,
    )
    revisions = providers.Factory(
        ObsidianRevisionStore, session=db_session, reader=note_reader
    )
    project_memory_review = providers.Factory(
        ProjectMemoryReview,
        reader=note_reader,
        read_page=providers.Factory(ObsidianMemoryReview, session=db_session),
    )
    # Service guards and compact-source reads must re-enter one task-owned lock.
    memory_compact_repo = providers.Singleton(
        ObsidianMemoryCompactRepository,
        vault_path=vault_config.provided.obsidian_vault_path,
        relative_dir=vault_config.provided.memory_compact_note_dir,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    recall_health_cache = providers.Singleton(RecallHealthTtlCache)
    context_retrieval_runtime = providers.Factory(
        create_context_retrieval_runtime,
        search_sources=providers.List(obsidian_context_search_source),
        retrieval_kernel_provider=retrieval_kernel_provider,
        embedding_provider=embedding_provider,
        vector_retrieval_enabled=embedding_config.provided.rag_vector_enabled,
        graph_signal_provider=graph_signal_provider,
        graph_candidate_expansion_provider=graph_candidate_expansion_provider,
        index_maintenance_coordinator=index_maintenance_coordinator,
        embedding_batch_transaction=context_embedding_batch_transaction,
        sibling_chunk_reader=obsidian_sibling_chunk_reader,
        session_rollback=db_session.provided.rollback,
        health_cache=recall_health_cache,
    )
    context_search_service = providers.Factory(
        _runtime_search_service,
        runtime=context_retrieval_runtime,
    )
    context_maintenance_service = providers.Factory(
        _runtime_maintenance_service,
        runtime=context_retrieval_runtime,
    )
    context_embedding_service = providers.Factory(
        _runtime_embedding_service,
        runtime=context_retrieval_runtime,
    )
    memory_compact_service = providers.Factory(
        MemoryCompactService,
        repository=memory_compact_repo,
        source_reader=providers.Factory(
            CanonicalMemoryCompactSourceReader,
            obsidian=note_reader,
            context_health=context_maintenance_service,
            compacts=memory_compact_repo,
            freshness_reader=providers.Factory(
                SqlAlchemyMemoryCompactFreshnessReader,
                session=db_session,
            ),
        ),
    )
    memory_temporal_recall_service = providers.Factory(
        MemoryTemporalRecallService,
        context_service=context_search_service,
        note_reader=note_reader,
        search_revisions=revisions.provided.search,
        kernel=retrieval_kernel_provider,
    )
