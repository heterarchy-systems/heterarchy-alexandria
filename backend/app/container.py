"""Application-level dependency-injector container."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import cast

from dependency_injector import containers, providers
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp_server.runtime_tool_catalog import registered_runtime_tool_names
from app.memory.application.contexts.graph.context_graph_candidate_expansion_service import (
    ContextGraphCandidateExpansionService,
)
from app.memory.application.reconciliation.cycles.memory_cycle_service import (
    MemoryCycleService,
)
from app.memory.application.reconciliation.cycles.memory_cycle_source_fence import (
    MemoryCycleSourceFence,
)
from app.memory.application.retrieval.recall.recall_service import RecallService
from app.memory.containers import MemoryContainer
from app.memory.domain.repositories.contexts.graph.context_graph_candidate_expansion_provider import (
    IContextGraphCandidateExpansionProvider,
)
from app.memory.domain.repositories.contexts.graph.context_graph_signal_provider import (
    IContextGraphSignalProvider,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_graph_candidate_hydrator import (
    ObsidianGraphCandidateHydrator,
)
from app.obsidian.application.graph.projection.obsidian_graph_context_signal_service import (
    ObsidianGraphContextSignalService,
)
from app.obsidian.containers import ObsidianContainer
from app.obsidian.domain.repositories.obsidian_graph_candidate_selection_compute_provider import (
    IObsidianGraphCandidateSelectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_candidate_selection_compute_provider import (
    create_native_obsidian_graph_candidate_selection_compute_provider,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_projection_compute_provider import (
    create_native_obsidian_graph_projection_compute_provider,
)
from app.obsidian.infrastructure.graph.postgresql_obsidian_graph_projection_repository import (
    create_postgresql_obsidian_graph_projection_repositories,
)
from app.obsidian.infrastructure.obsidian_report_bundle_run_store import (
    ObsidianReportBundleRunStore,
)
from app.operations.application.diagnostics.operational_retrieval_diagnostics_service import (
    OperationalRetrievalDiagnosticsService,
)
from app.operations.application.maintenance_batch_note_write_service import (
    MaintenanceBatchNoteWriteService,
)
from app.operations.application.readiness.operational_readiness_cache import (
    NoopOperationalReadinessCache,
    OperationalReadinessCache,
)
from app.operations.application.readiness.operational_runtime_provenance_service import (
    OperationalRuntimeProvenanceService,
)
from app.operations.application.skill_contract.skill_contract_status_service import (
    SkillContractStatusService,
)
from app.operations.application.skill_contract.skill_publication_policy import (
    configured_skill_runtime_provider,
)
from app.operations.application.steward.memory_steward_service import (
    MemoryStewardDiagnoseService,
    MemoryStewardSealService,
)
from app.operations.infrastructure.redis_operational_readiness_cache import (
    RedisOperationalReadinessCache,
    RedisReadinessClient,
)
from app.platform.composition.obsidian import create_obsidian_exact_selector_resolver
from app.platform.composition.operations import (
    create_maintenance_dead_letter_reader,
    create_maintenance_dead_letter_writer,
    create_maintenance_job_submitter,
    create_operational_readiness_service,
)
from app.platform.composition.recovery import (
    create_maintenance_dlq_service,
    create_recovery_callbacks,
)
from app.platform.config.app_config import AppConfig
from app.platform.config.database_config import DatabaseConfig
from app.platform.config.mcp_config import McpApiConfig, McpConfig
from app.platform.config.memory_config import EmbeddingConfig
from app.platform.config.redis_config import (
    MaintenanceQueueConfig,
    RedisConfig,
)
from app.platform.config.vault_config import VaultConfig
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.infrastructure.database import Database
from app.shared.infrastructure.postgres_advisory_lock import PostgresAdvisoryLock
from app.shared.infrastructure.redis_client import initialize_redis_client
from app.shared.security.secret_cipher import SecretCipher, SecretCipherSettings


@asynccontextmanager
async def initialize_database(database_url: str) -> AsyncGenerator[Database]:
    """Provision the database engine with startup/shutdown lifecycle.

    Application lifecycle health probes own connectivity checks. Constructing
    the engine must not make canonical source reads depend on PostgreSQL uptime.

    Args:
        database_url [str]: Async SQLAlchemy database URL used to create the resource.

        database_url: Database url used by this operation.
    Yields:
        Database: Initialized database resource for the application lifecycle.
    """
    database = Database(database_url=database_url)
    try:
        yield database
    finally:
        await database.shutdown()


def create_operational_readiness_cache(
    config: RedisConfig,
    client: Redis | None,
) -> OperationalReadinessCache:
    """Create an optional Redis readiness cache with a no-op fallback.

    Args:
        config: Validated optional Redis settings.
        client: Shared process-wide Redis client, or None when disabled.

    Returns:
        Redis-backed or disabled operational-readiness cache.
    """
    if config.url is None or client is None:
        return NoopOperationalReadinessCache()
    return RedisOperationalReadinessCache(
        client=cast(RedisReadinessClient, client),
        ttl_seconds=config.operational_readiness_ttl_seconds,
    )


def create_session(database: Database) -> AsyncSession:
    """Create a request-local async SQLAlchemy session from Database.

    Args:
        database [Database]: Value supplied to create_session.

        database: Database used by this operation.
    Returns:
        AsyncSession: Value produced by create_session.
    """
    return database.session()


def create_index_maintenance_coordinator(
    database: Database,
) -> IndexMaintenanceCoordinator:
    """Create one process and cross-process index write coordinator.

    Args:
        database: Initialized PostgreSQL database resource.

    Returns:
        Coordinator bound to the database-specific advisory lock when applicable.
    """
    return IndexMaintenanceCoordinator(
        process_lock=PostgresAdvisoryLock(
            database.engine,
            namespace="heterarchy-alexandria:index-maintenance",
        ),
        allow_concurrent_writes=True,
    )


def create_secret_cipher(config: AppConfig) -> SecretCipher:
    """Create the provider secret cipher from typed service settings.

    Args:
        config: Typed service configuration.

    Returns:
        SecretCipher: Configured credential cipher.
    """
    settings = SecretCipherSettings(
        app_name=config.app_name,
        app_env=config.app_env,
        secret_encryption_key=config.secret_encryption_key,
    )
    cipher = SecretCipher.from_settings(settings)
    return cipher


def create_graph_signal_provider(
    reader: IObsidianGraphProjectionReader,
) -> IContextGraphSignalProvider:
    """Create Context graph evidence over the active PostgreSQL/Rust projection."""
    return ObsidianGraphContextSignalService(reader=reader)


def create_graph_candidate_expansion_provider(
    reader: IObsidianGraphProjectionReader,
    selector: IObsidianGraphCandidateSelectionComputeProvider,
    session: AsyncSession,
) -> IContextGraphCandidateExpansionProvider:
    """Create the measured AUTO-only multi-hop graph expansion provider."""
    return ContextGraphCandidateExpansionService(
        projection_reader=reader,
        selector=selector,
        hydrator=ObsidianGraphCandidateHydrator(session),
    )


def maintenance_embedding_config(
    config: EmbeddingConfig, queue: MaintenanceQueueConfig
) -> EmbeddingConfig:
    """Use the maintenance thread budget with the API's embedding model settings.

    Args:
        config: Application embedding configuration.
        queue: Validated maintenance queue settings.

    Returns:
        Embedding configuration for background reindexing.
    """
    return config.model_copy(update={"rag_embedding_threads": queue.embedding_threads})


class ApplicationContainer(containers.DeclarativeContainer):
    """Root container for shared application resources."""

    wiring_config = containers.WiringConfiguration(
        packages=[
            "app.connections.interface.routers",
            "app.memory.interface.routers",
            "app.obsidian.interface.routers",
            "app.operations.interface.routers",
        ],
    )

    app_config = providers.Singleton(AppConfig)
    mcp_config = providers.Singleton(McpConfig)
    mcp_api_config = providers.Singleton(McpApiConfig)
    embedding_config = providers.Singleton(EmbeddingConfig)
    vault_config = providers.Singleton(VaultConfig)
    secret_cipher = providers.Singleton(create_secret_cipher, config=app_config)
    database_config = providers.Singleton(DatabaseConfig)
    redis_config = providers.Singleton(RedisConfig)
    maintenance_queue_config = providers.Singleton(MaintenanceQueueConfig)
    database = providers.Resource(
        initialize_database,
        database_url=database_config.provided.url,
    )
    redis_client = providers.Resource(
        initialize_redis_client,
        config=redis_config,
    )
    operational_readiness_cache = providers.Factory(
        create_operational_readiness_cache,
        config=redis_config,
        client=redis_client,
    )
    maintenance_job_submitter = providers.Resource(
        create_maintenance_job_submitter,
        client=redis_client,
        config=maintenance_queue_config,
    )
    maintenance_dead_letter_reader = providers.Resource(
        create_maintenance_dead_letter_reader,
        client=redis_client,
        config=maintenance_queue_config,
        submitter=maintenance_job_submitter,
    )
    maintenance_dead_letter_writer = providers.Resource(
        create_maintenance_dead_letter_writer,
        client=redis_client,
        config=maintenance_queue_config,
        submitter=maintenance_job_submitter,
        reader=maintenance_dead_letter_reader,
    )
    maintenance_batch_note_write_service = providers.Factory(
        MaintenanceBatchNoteWriteService,
        database=database,
        submitter=maintenance_job_submitter,
    )
    db_session = providers.Factory(create_session, database=database)
    index_maintenance_coordinator = providers.Resource(
        create_index_maintenance_coordinator,
        database=database,
    )
    graph_projection_compute_provider = providers.Singleton(
        create_native_obsidian_graph_projection_compute_provider
    )
    graph_projection_repositories = providers.Singleton(
        create_postgresql_obsidian_graph_projection_repositories,
        database=database,
        compute_provider=graph_projection_compute_provider,
    )
    graph_projection_reader = graph_projection_repositories.provided.reader
    graph_projection_writer = graph_projection_repositories.provided.writer
    graph_signal_provider = providers.Factory(
        create_graph_signal_provider,
        reader=graph_projection_reader,
    )
    graph_candidate_selection_compute_provider = providers.Singleton(
        create_native_obsidian_graph_candidate_selection_compute_provider
    )
    graph_candidate_expansion_provider = providers.Factory(
        create_graph_candidate_expansion_provider,
        reader=graph_projection_reader,
        selector=graph_candidate_selection_compute_provider,
        session=db_session,
    )
    memory = providers.Container(
        MemoryContainer,
        db_session=db_session,
        embedding_config=embedding_config,
        vault_config=vault_config,
        graph_signal_provider=graph_signal_provider,
        graph_candidate_expansion_provider=graph_candidate_expansion_provider,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    maintenance_memory = providers.Container(
        MemoryContainer,
        db_session=db_session,
        embedding_config=providers.Singleton(
            maintenance_embedding_config,
            config=embedding_config,
            queue=maintenance_queue_config,
        ),
        vault_config=vault_config,
        graph_signal_provider=providers.Object(None),
        graph_candidate_expansion_provider=providers.Object(None),
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    obsidian = providers.Container(
        ObsidianContainer,
        db_session=db_session,
        database=database,
        app_config=app_config,
        embedding_config=embedding_config,
        vault_config=vault_config,
        memory_context_service=memory.context_maintenance_service,
        memory_embedding_recovery_service=memory.context_embedding_recovery_service,
        graph_projection_reader=graph_projection_reader,
        graph_projection_writer=graph_projection_writer,
        index_maintenance_coordinator=index_maintenance_coordinator,
    )
    operational_retrieval_diagnostics_service = providers.Factory(
        OperationalRetrievalDiagnosticsService,
        context_service=memory.context_search_service,
    )
    recall_exact_selector_resolver = providers.Factory(
        create_obsidian_exact_selector_resolver,
        obsidian_runtime=obsidian.obsidian_runtime,
        canonical_identity_service=obsidian.canonical_identity_service,
    )
    recall_service = providers.Factory(
        RecallService,
        context_service=memory.context_search_service,
        temporal_recall_service=memory.memory_temporal_recall_service,
        exact_selector_resolver=recall_exact_selector_resolver,
    )
    memory_cycle_source_fence = providers.Factory(
        MemoryCycleSourceFence,
        source=obsidian.note_reader,
        context_reader=memory.context_query_service,
    )
    memory_cycle_service = providers.Factory(
        MemoryCycleService,
        existing_reconciliation_service=memory.memory_existing_reconciliation_service,
        context_service=memory.context_search_service,
        source_fence=memory_cycle_source_fence,
        reconciliation_repository=memory.reconciliation_repo,
        reconciliation_apply_service=memory.reconciliation_apply_service,
        compact_service=memory.memory_compact_service,
        compact_policy=memory.memory_compact_reconciliation_policy,
        index_maintenance_coordinator=index_maintenance_coordinator,
        checkpoint_store=providers.Factory(
            ObsidianReportBundleRunStore,
            vault_path=obsidian.vault_config_store.provided.current.call().vault_path,
        ),
        commit_projection=db_session.provided.commit,
        rollback_projection=db_session.provided.rollback,
    )
    operational_runtime_provenance_service = providers.Singleton(
        OperationalRuntimeProvenanceService,
        config=app_config,
    )
    skill_contract_status_service = providers.Singleton(
        SkillContractStatusService,
        config=app_config,
        tool_names_provider=registered_runtime_tool_names,
        runtime_contract_provider=providers.Callable(
            configured_skill_runtime_provider, config=app_config
        ),
        vault_config_store=obsidian.vault_config_store,
    )
    maintenance_dlq_service = providers.Factory(
        create_maintenance_dlq_service,
        database=database,
        reader=maintenance_dead_letter_reader,
        writer=maintenance_dead_letter_writer,
        archive_namespace=maintenance_queue_config.provided.dead_letter_stream_name,
        outcome_factory=obsidian.mutation_outcome_service.provider,
    )
    recovery_callbacks = providers.Factory(
        create_recovery_callbacks,
        config=embedding_config,
        database=database,
        embedding_owner=memory.context_embedding_recovery_service,
        graph_factory=obsidian.graph_projection_rebuild_service.provider,
        links_factory=obsidian.graph_issue_list_service.provider,
        compact_factory=memory.memory_compact_service.provider,
        dead_letter_reader=maintenance_dead_letter_reader,
        dlq_service=maintenance_dlq_service,
    )
    operational_readiness_service = providers.Factory(
        create_operational_readiness_service,
        config=app_config,
        database=database,
        context_retrieval_runtime=memory.context_retrieval_runtime,
        obsidian_runtime=obsidian.obsidian_runtime,
        reconciliation_service=memory.memory_reconciliation_readiness_service,
        readiness_cache=operational_readiness_cache,
        projection_integrity_service=obsidian.context_projection_integrity_service,
        runtime_provenance_service=operational_runtime_provenance_service,
        graph_projection_service=obsidian.graph_projection_rebuild_service,
    )
    memory_steward_diagnose_service = providers.Factory(
        MemoryStewardDiagnoseService,
        readiness_service=operational_readiness_service,
        maintenance_queue=maintenance_job_submitter,
        compact_port=memory.memory_compact_service,
    )
    memory_steward_seal_service = providers.Factory(
        MemoryStewardSealService,
        readiness_service=operational_readiness_service,
        maintenance_queue=maintenance_job_submitter,
        compact_port=memory.memory_compact_service,
    )
