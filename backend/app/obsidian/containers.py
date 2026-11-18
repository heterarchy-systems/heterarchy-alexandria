"""Dependency-injector container for Obsidian bounded context."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from dependency_injector import containers, providers
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
    ContextEmbeddingMaintenanceService,
)
from app.memory.application.contexts.embedding.context_embedding_recovery_service import (
    ContextEmbeddingRecoveryService,
)
from app.memory.application.integration.context_projection_integrity_service import (
    ContextProjectionIntegrityService,
)
from app.memory.infrastructure.repositories.contexts.change_log.obsidian_context_change_recorder import (
    record_obsidian_context_change,
)
from app.memory.infrastructure.repositories.projection_integrity.projection_integrity_store import (
    ContextProjectionIntegrityStore,
)
from app.obsidian.application.graph.diagnostics.obsidian_graph_issue_list_service import (
    ObsidianGraphIssueListService,
)
from app.obsidian.application.graph.diagnostics.obsidian_graph_note_diagnostics_service import (
    ObsidianGraphNoteDiagnosticsService,
)
from app.obsidian.application.graph.diagnostics.obsidian_graph_orphan_census_service import (
    ObsidianGraphOrphanCensusService,
)
from app.obsidian.application.graph.obsidian_graph_service import ObsidianGraphService
from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionRebuildService,
)
from app.obsidian.application.graph.projection.obsidian_graph_projection_source_builder import (
    ObsidianGraphProjectionSourceBuilder,
)
from app.obsidian.application.notes.mutations.outcome_service import (
    ObsidianMutationOutcomeService,
)
from app.obsidian.application.notes.relations.obsidian_relate_service import (
    ObsidianRelateService,
)
from app.obsidian.application.notes.report_bundles.obsidian_report_bundle_service import (
    ObsidianReportBundleService,
)
from app.obsidian.application.notes.verified_upsert.obsidian_verified_upsert_service import (
    ObsidianVerifiedUpsertService,
)
from app.obsidian.application.service.managed_spec.managed_spec_adapters import (
    ObsidianManagedSpecCheckpointStore,
    ObsidianManagedSpecOutputWriter,
)
from app.obsidian.application.service.managed_spec.managed_spec_execution_service import (
    ManagedSpecExecutionService,
)
from app.obsidian.application.service.notes.obsidian_batch_note_service import (
    ObsidianBatchNoteService,
)
from app.obsidian.application.service.vault.obsidian_temporal_coverage_service import (
    ObsidianTemporalCoverageService,
)
from app.obsidian.application.service.vault.obsidian_vault_reindex_service import (
    ObsidianVaultReindexService,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
    IObsidianGraphProjectionWriter,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_diagnostics_compute_provider import (
    create_native_obsidian_graph_diagnostics_compute_provider,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_projection_compute_provider import (
    create_native_obsidian_graph_projection_compute_provider,
)
from app.obsidian.infrastructure.graph.sqlalchemy_obsidian_graph_projection_source import (
    SqlAlchemyObsidianGraphProjectionSource,
)
from app.obsidian.infrastructure.obsidian_report_bundle_run_store import (
    ObsidianReportBundleRunStore,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.operations.application.skill_contract.skill_publication_policy import (
    SkillPublicationPolicy,
    configured_skill_runtime_provider,
)
from app.platform.composition.obsidian import (
    ObsidianRuntime,
    create_obsidian_canonical_identity_service,
    create_obsidian_recovery_sources,
    create_obsidian_runtime,
)
from app.platform.config.app_config import AppConfig
from app.platform.config.memory_config import EmbeddingConfig
from app.platform.config.vault_config import VaultConfig
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.infrastructure.database import Database


def _build_context_reindex_hook(
    enabled: bool,
    context_maintenance_service: ContextEmbeddingMaintenanceService | None,
    recovery_service: ContextEmbeddingRecoveryService | None,
    projection_integrity_service: ContextProjectionIntegrityService,
) -> Callable[[], Awaitable[None]] | None:
    """Build an async hook that backfills context embeddings after vault reindex.

    Args:
        enabled: Whether the capability is enabled.
        context_maintenance_service: Context embedding maintenance owner.
        recovery_service: Recovery service dependency.
        projection_integrity_service: Full indexed-note Context projection scanner.

    Returns:
        Constructed context reindex hook.
    """

    async def _hook(note_ids: Sequence[str] | None = None) -> None:
        """Execute hook for one compile outcome.

        Args:
            note_ids: Compile-invalidated note identities to re-embed first.
        """
        await projection_integrity_service.refresh()
        if (
            enabled
            and context_maintenance_service is not None
            and recovery_service is not None
        ):
            if note_ids:
                recovery_service.record_invalidations(note_ids)
            await recovery_service.recover(context_maintenance_service)

    return _hook


def _context_embedding_fingerprint_key(
    context_maintenance_service: ContextEmbeddingMaintenanceService | None,
) -> str | None:
    """Expose Memory's existing embedding pipeline fingerprint authority."""
    if context_maintenance_service is None:
        return None
    return context_maintenance_service.embedding_fingerprint_key


def _create_report_bundle_service(
    obsidian_runtime: ObsidianRuntime,
    graph_projection_rebuild_service: ObsidianGraphProjectionRebuildService,
    graph_service: ObsidianGraphService,
    vault_config_store: ObsidianVaultConfigStore,
    index_maintenance_coordinator: IndexMaintenanceCoordinator,
) -> ObsidianReportBundleService:
    """Compose report verification and reindex owners from one source runtime."""
    vault_reindex_service = ObsidianVaultReindexService(
        vault_service=obsidian_runtime.vault,
        graph_projection_rebuild_service=graph_projection_rebuild_service,
    )
    return ObsidianReportBundleService(
        note_service=obsidian_runtime.notes,
        reader=obsidian_runtime.notes.reader,
        inventory=obsidian_runtime.inventory,
        vault_reindex_service=vault_reindex_service,
        graph_service=graph_service,
        vault_config_store=vault_config_store,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )


class ObsidianContainer(containers.DeclarativeContainer):
    """Container for Obsidian vault and index services."""

    db_session = providers.Dependency(instance_of=AsyncSession)
    database = providers.Dependency(instance_of=Database)
    app_config = providers.Dependency(instance_of=AppConfig)
    embedding_config = providers.Dependency(instance_of=EmbeddingConfig)
    vault_config = providers.Dependency(instance_of=VaultConfig)
    memory_context_service = providers.Dependency(
        instance_of=ContextEmbeddingMaintenanceService,
        default=None,
    )
    memory_embedding_recovery_service = providers.Dependency(
        instance_of=ContextEmbeddingRecoveryService,
        default=None,
    )
    graph_projection_reader = providers.Dependency(
        instance_of=IObsidianGraphProjectionReader
    )
    graph_projection_writer = providers.Dependency(
        instance_of=IObsidianGraphProjectionWriter
    )
    index_maintenance_coordinator = providers.Dependency(
        instance_of=IndexMaintenanceCoordinator
    )
    index_repo = providers.Factory(
        create_obsidian_index_repositories,
        session=db_session,
        context_change_recorder=record_obsidian_context_change,
    )
    context_projection_integrity_store = providers.Factory(
        ContextProjectionIntegrityStore,
        session=db_session,
    )
    context_projection_integrity_service = providers.Factory(
        ContextProjectionIntegrityService,
        source=index_repo.provided.state,
        repository=context_projection_integrity_store,
        max_age_seconds=vault_config.provided.projection_integrity_max_age_seconds,
    )
    graph_projection_source = providers.Factory(
        SqlAlchemyObsidianGraphProjectionSource,
        session=db_session,
    )
    graph_projection_compute_provider = providers.Singleton(
        create_native_obsidian_graph_projection_compute_provider,
    )
    graph_projection_source_builder = providers.Factory(
        ObsidianGraphProjectionSourceBuilder,
        source=graph_projection_source,
        compute_provider=graph_projection_compute_provider,
    )
    graph_projection_rebuild_service = providers.Factory(
        ObsidianGraphProjectionRebuildService,
        source_builder=graph_projection_source_builder,
        reader=graph_projection_reader,
        writer=graph_projection_writer,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    graph_issue_list_service = providers.Factory(
        ObsidianGraphIssueListService,
        source=graph_projection_source,
        compute_provider=graph_projection_compute_provider,
        projection_status=graph_projection_rebuild_service.provided.status,
    )
    vault_config_store = providers.Singleton(
        ObsidianVaultConfigStore,
        default_vault_path=vault_config.provided.obsidian_vault_path,
        default_alexandria_root=vault_config.provided.alexandria_obsidian_root,
        config_path=vault_config.provided.obsidian_vault_config_path,
    )
    graph_note_diagnostics_service = providers.Factory(
        ObsidianGraphNoteDiagnosticsService,
        repository=index_repo,
        source=graph_projection_source,
        projection_service=graph_projection_rebuild_service,
        vault_config_store=vault_config_store,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    skill_publication_policy = providers.Singleton(
        SkillPublicationPolicy,
        runtime_provider=providers.Callable(
            configured_skill_runtime_provider, config=app_config
        ),
    )
    obsidian_runtime = providers.Factory(
        create_obsidian_runtime,
        skill_publication_policy=skill_publication_policy,
        repository=index_repo,
        vault_config_store=vault_config_store,
        context_reindex_hook=providers.Factory(
            _build_context_reindex_hook,
            enabled=embedding_config.provided.rag_embedding_recovery_on_vault_reindex,
            context_maintenance_service=memory_context_service,
            recovery_service=memory_embedding_recovery_service,
            projection_integrity_service=context_projection_integrity_service,
        ),
        embedding_fingerprint_key=providers.Callable(
            _context_embedding_fingerprint_key,
            context_maintenance_service=memory_context_service,
        ),
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    note_service = obsidian_runtime.provided.notes
    note_reader = note_service.provided.reader
    note_repair_service = note_service.provided.repairer
    note_body_patcher = note_service.provided.body_patcher
    vault_lifecycle_service = obsidian_runtime.provided.vault
    vault_inventory_service = obsidian_runtime.provided.inventory
    vault_move_service = obsidian_runtime.provided.moves
    index_error_repair_service = obsidian_runtime.provided.index_errors
    legacy_metadata_repair_service = obsidian_runtime.provided.legacy_metadata
    recovery_sources = providers.Factory(
        create_obsidian_recovery_sources,
        obsidian_runtime=obsidian_runtime,
    )
    vault_reindex_service = providers.Factory(
        ObsidianVaultReindexService,
        vault_service=obsidian_runtime.provided.vault,
        graph_projection_rebuild_service=graph_projection_rebuild_service,
    )
    batch_note_service = providers.Factory(
        ObsidianBatchNoteService,
        note_service=note_service,
        diagnostics_service=graph_note_diagnostics_service,
    )
    graph_service = providers.Factory(
        ObsidianGraphService,
        repository=index_repo.provided.notes,
        graph_reader=graph_projection_reader,
    )
    report_bundle_service = providers.Factory(
        _create_report_bundle_service,
        obsidian_runtime=obsidian_runtime,
        graph_projection_rebuild_service=graph_projection_rebuild_service,
        graph_service=graph_service,
        vault_config_store=vault_config_store,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    canonical_identity_service = providers.Factory(
        create_obsidian_canonical_identity_service,
        obsidian_runtime=obsidian_runtime,
        vault_config_store=vault_config_store,
    )
    verified_upsert_service = providers.Factory(
        ObsidianVerifiedUpsertService,
        note_service=note_service,
        canonical_identity_service=canonical_identity_service,
        vault_config_store=vault_config_store,
        index_maintenance_coordinator=index_maintenance_coordinator,
        commit_projection=db_session.provided.commit,
        rollback_projection=db_session.provided.rollback,
    )
    temporal_coverage_service = providers.Factory(
        ObsidianTemporalCoverageService,
        vault_config_store=vault_config_store,
    )
    graph_diagnostics_compute_provider = providers.Singleton(
        create_native_obsidian_graph_diagnostics_compute_provider
    )
    graph_orphan_census_service = providers.Factory(
        ObsidianGraphOrphanCensusService,
        graph_reader=graph_projection_reader,
        vault_config_store=vault_config_store,
        compute_provider=graph_diagnostics_compute_provider,
        index_maintenance_coordinator=index_maintenance_coordinator,
        source_reader=note_reader,
    )
    mutation_outcome_service = providers.Factory(
        ObsidianMutationOutcomeService,
        reader=note_reader,
        vault_config_store=vault_config_store,
    )
    relate_service = providers.Factory(
        ObsidianRelateService,
        note_service=note_service,
        graph_note_diagnostics_service=graph_note_diagnostics_service,
        graph_service=graph_service,
        graph_reader=graph_projection_reader,
        vault_config_store=vault_config_store,
        index_maintenance_coordinator=index_maintenance_coordinator,
        commit_projection=db_session.provided.commit,
        rollback_projection=db_session.provided.rollback,
    )
    managed_spec_checkpoint_store = providers.Factory(
        ObsidianManagedSpecCheckpointStore,
        run_store=providers.Factory(
            ObsidianReportBundleRunStore,
            vault_path=vault_config_store.provided.current.call().vault_path,
        ),
    )
    managed_spec_output_writer = providers.Factory(
        ObsidianManagedSpecOutputWriter,
        service=verified_upsert_service,
    )
    managed_spec_service = providers.Factory(
        ManagedSpecExecutionService,
        source=note_reader,
        checkpoint_store=managed_spec_checkpoint_store,
        output_writer=managed_spec_output_writer,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
