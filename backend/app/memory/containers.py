"""Dependency-injector container for memory bounded context."""

from __future__ import annotations

from dependency_injector import containers, providers
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.application.contexts.embedding.context_embedding_recovery_service import (
    ContextEmbeddingRecoveryService,
)
from app.memory.application.contexts.records.context_record_lifecycle_service import (
    ContextRecordLifecycleService,
)
from app.memory.application.contexts.records.context_record_query_service import (
    ContextRecordQueryService,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.application.memory_compacts.resume_package.resume_package_service import (
    MemoryResumePackageService,
)
from app.memory.application.memory_compacts.review.memory_compact_source_gateway import (
    CanonicalMemoryCompactSourceReader,
)
from app.memory.application.reconciliation.candidates.context_memory_candidate_recall_source import (
    ContextMemoryCandidateRecallSource,
)
from app.memory.application.reconciliation.candidates.memory_candidate_recall_service import (
    MemoryCandidateRecallService,
)
from app.memory.application.reconciliation.candidates.memory_candidate_service import (
    MemoryCandidateService,
)
from app.memory.application.reconciliation.candidates.memory_evolution_candidate_evidence_service import (
    MemoryEvolutionCandidateEvidenceService,
)
from app.memory.application.reconciliation.candidates.memory_relation_classifier import (
    MemoryRelationClassifier,
)
from app.memory.application.reconciliation.compacts.memory_compact_reconciliation_policy import (
    MemoryCompactReconciliationPolicy,
)
from app.memory.application.reconciliation.compacts.memory_compact_reconciliation_service import (
    MemoryCompactReconciliationService,
)
from app.memory.application.reconciliation.conflicts.memory_conflict_service import (
    MemoryConflictService,
)
from app.memory.application.reconciliation.conflicts.memory_temporal_recall_service import (
    MemoryTemporalRecallService,
)
from app.memory.application.reconciliation.plans.memory_reconciliation_apply_service import (
    MemoryReconciliationApplyService,
)
from app.memory.application.reconciliation.plans.memory_reconciliation_plan_service import (
    MemoryReconciliationPlanService,
)
from app.memory.application.reconciliation.plans.memory_reconciliation_preview_service import (
    MemoryReconciliationPreviewService,
)
from app.memory.application.reconciliation.plans.memory_reconciliation_query_service import (
    MemoryReconciliationQueryService,
)
from app.memory.application.reconciliation.runtime.memory_existing_reconciliation_service import (
    MemoryExistingReconciliationService,
)
from app.memory.application.reconciliation.runtime.memory_reconciliation_readiness_service import (
    MemoryReconciliationReadinessService,
)
from app.memory.application.retrieval.embeddings.embedding_factory import (
    create_embedding_provider,
)
from app.memory.infrastructure.context_embedding_batch_transaction import (
    SqlAlchemyContextEmbeddingBatchTransaction,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.memory.infrastructure.providers.native_memory_reconciliation_candidate_compute_provider import (
    create_native_memory_reconciliation_candidate_compute_provider,
)
from app.memory.infrastructure.repositories.context_repository import (
    SqlAlchemyContextRepository,
)
from app.memory.infrastructure.repositories.contexts.change_log.obsidian_context_change_recorder import (
    record_obsidian_context_change,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_search_source import (
    SqlAlchemyObsidianContextSearchSource,
)
from app.memory.infrastructure.repositories.memory_compact_repository import (
    ObsidianMemoryCompactRepository,
)
from app.memory.infrastructure.repositories.memory_reconciliation_readiness_repository import (
    SqlAlchemyMemoryReconciliationReadinessRepository,
)
from app.memory.infrastructure.repositories.memory_reconciliation_repository import (
    SqlAlchemyMemoryReconciliationRepository,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.memory import (
    create_context_retrieval_runtime,
    create_obsidian_canonical_context_gateway,
    create_obsidian_memory_canonical_mutation_gateway,
)
from app.platform.composition.obsidian import (
    create_obsidian_runtime,
)
from app.platform.config.memory_config import (
    EmbeddingConfig,
    EmbeddingModelArtifactConfig,
)
from app.platform.config.vault_config import VaultConfig
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


class MemoryContainer(containers.DeclarativeContainer):
    """Container for scoped memory/context-vault components."""

    db_session = providers.Dependency(instance_of=AsyncSession)
    embedding_config = providers.Dependency(instance_of=EmbeddingConfig)
    vault_config = providers.Dependency(instance_of=VaultConfig)
    graph_signal_provider = providers.Dependency(default=None)
    graph_candidate_expansion_provider = providers.Dependency(default=None)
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
    context_repo = providers.Factory(SqlAlchemyContextRepository, session=db_session)
    obsidian_context_search_source = providers.Factory(
        SqlAlchemyObsidianContextSearchSource,
        session=db_session,
    )
    retrieval_kernel_provider = providers.Singleton(
        create_native_context_retrieval_kernel_provider
    )
    context_reindex_manifest_validator = providers.Singleton()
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
        context_change_recorder=record_obsidian_context_change,
    )
    obsidian_runtime = providers.Factory(
        create_obsidian_runtime,
        repository=obsidian_index_repo,
        vault_config_store=obsidian_vault_config_store,
    )
    note_reader = obsidian_runtime.provided.notes.provided.reader
    canonical_context_gateway = providers.Factory(
        create_obsidian_canonical_context_gateway,
        obsidian_runtime=obsidian_runtime,
    )
    # Service guards and compact-source reads must re-enter one task-owned lock.
    memory_compact_repo = providers.Singleton(
        ObsidianMemoryCompactRepository,
        vault_path=vault_config.provided.obsidian_vault_path,
        relative_dir=vault_config.provided.memory_compact_note_dir,
    )
    context_query_service = providers.Factory(
        ContextRecordQueryService,
        repository=context_repo,
        canonical_repository=canonical_context_gateway,
    )
    context_lifecycle_service = providers.Factory(
        ContextRecordLifecycleService,
        repository=context_repo,
        canonical_repository=canonical_context_gateway,
    )
    context_retrieval_runtime = providers.Factory(
        create_context_retrieval_runtime,
        repository=context_repo,
        retrieval_kernel_provider=retrieval_kernel_provider,
        embedding_provider=embedding_provider,
        vector_retrieval_enabled=embedding_config.provided.rag_vector_enabled,
        extra_search_sources=providers.List(obsidian_context_search_source),
        graph_signal_provider=graph_signal_provider,
        graph_candidate_expansion_provider=graph_candidate_expansion_provider,
        index_maintenance_coordinator=index_maintenance_coordinator,
        embedding_batch_transaction=context_embedding_batch_transaction,
    )
    context_search_service = context_retrieval_runtime.provided.search
    context_maintenance_service = context_retrieval_runtime.provided.maintenance
    context_embedding_service = context_retrieval_runtime.provided.embedding
    context_embedding_recovery_service = providers.Singleton(
        ContextEmbeddingRecoveryService,
        batch_size=embedding_config.provided.rag_embedding_recovery_batch_size,
        max_batches=embedding_config.provided.rag_embedding_recovery_max_batches,
    )
    memory_compact_service = providers.Factory(
        MemoryCompactService,
        repository=memory_compact_repo,
        source_reader=providers.Factory(
            CanonicalMemoryCompactSourceReader,
            obsidian=note_reader,
            contexts=context_query_service,
            context_health=context_maintenance_service,
            compacts=memory_compact_repo,
        ),
    )
    memory_resume_package_service = providers.Factory(
        MemoryResumePackageService,
        compact_service=memory_compact_service,
        evidence_source=context_query_service,
    )
    reconciliation_readiness_repo = providers.Factory(
        SqlAlchemyMemoryReconciliationReadinessRepository,
        session=db_session,
    )
    reconciliation_repo = providers.Factory(
        SqlAlchemyMemoryReconciliationRepository,
        session=db_session,
    )
    reconciliation_candidate_service = providers.Factory(MemoryCandidateService)
    reconciliation_candidate_compute_provider = providers.Singleton(
        create_native_memory_reconciliation_candidate_compute_provider
    )
    reconciliation_candidate_evidence_service = providers.Factory(
        MemoryEvolutionCandidateEvidenceService,
        provider=reconciliation_candidate_compute_provider,
        embedding_provider=embedding_provider,
    )
    reconciliation_recall_source = providers.Factory(
        ContextMemoryCandidateRecallSource,
        search_service=context_search_service,
    )
    reconciliation_recall_service = providers.Factory(
        MemoryCandidateRecallService,
        recall_source=reconciliation_recall_source,
        repository=reconciliation_repo,
    )
    reconciliation_classifier = providers.Factory(
        MemoryRelationClassifier,
    )
    reconciliation_plan_service = providers.Factory(MemoryReconciliationPlanService)
    reconciliation_preview_service = providers.Factory(
        MemoryReconciliationPreviewService,
        candidate_service=reconciliation_candidate_service,
        recall_service=reconciliation_recall_service,
        candidate_evidence_service=reconciliation_candidate_evidence_service,
        classifier=reconciliation_classifier,
        plan_service=reconciliation_plan_service,
        repository=reconciliation_repo,
    )
    reconciliation_canonical_gateway = providers.Factory(
        create_obsidian_memory_canonical_mutation_gateway,
        obsidian_runtime=obsidian_runtime,
    )
    reconciliation_apply_service = providers.Factory(
        MemoryReconciliationApplyService,
        repository=reconciliation_repo,
        canonical_gateway=reconciliation_canonical_gateway,
    )
    reconciliation_query_service = providers.Factory(
        MemoryReconciliationQueryService,
        repository=reconciliation_repo,
    )
    memory_temporal_recall_service = providers.Factory(
        MemoryTemporalRecallService,
        context_service=context_search_service,
        repository=reconciliation_repo,
    )
    memory_compact_reconciliation_policy = providers.Factory(
        MemoryCompactReconciliationPolicy
    )
    memory_compact_reconciliation_service = providers.Factory(
        MemoryCompactReconciliationService,
        temporal_recall_service=memory_temporal_recall_service,
        policy=memory_compact_reconciliation_policy,
    )
    memory_existing_reconciliation_service = providers.Factory(
        MemoryExistingReconciliationService,
        context_service=context_query_service,
        candidate_service=reconciliation_candidate_service,
        recall_service=reconciliation_recall_service,
        classifier=reconciliation_classifier,
        plan_service=reconciliation_plan_service,
        repository=reconciliation_repo,
    )
    memory_reconciliation_readiness_service = providers.Factory(
        MemoryReconciliationReadinessService,
        repository=reconciliation_readiness_repo,
        context_service=context_query_service,
    )
    memory_conflict_service = providers.Factory(
        MemoryConflictService,
        repository=reconciliation_repo,
    )
