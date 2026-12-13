"""Application-level dependency-injector container."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from dependency_injector import containers, providers
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.application.contexts.graph.context_graph_candidate_expansion_service import (
    ContextGraphCandidateExpansionService,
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
from app.operations.application.readiness.operational_readiness_cache import (
    InMemoryOperationalReadinessCache,
    NoopOperationalReadinessCache,
    OperationalDataIntegrityCache,
    OperationalReadinessCache,
)
from app.operations.application.readiness.operational_runtime_provenance_service import (
    OperationalRuntimeProvenanceService,
)
from app.operations.application.steward.memory_steward_compact_service import (
    MemoryStewardCompactService,
)
from app.platform.composition.obsidian import create_obsidian_exact_selector_resolver
from app.platform.composition.operations import (
    create_maintenance_job_submitter,
    create_operational_readiness_service,
)
from app.platform.config.app_config import AppConfig
from app.platform.config.database_config import DatabaseConfig
from app.platform.config.maintenance_config import (
    MaintenanceQueueConfig,
    StatusCacheConfig,
)
from app.platform.config.mcp_config import McpApiConfig, McpConfig
from app.platform.config.memory_config import EmbeddingConfig
from app.platform.config.vault_config import VaultConfig
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.infrastructure.database import Database
from app.shared.infrastructure.postgres_advisory_lock import PostgresAdvisoryLock
from app.shared.security.secret_cipher import SecretCipher, SecretCipherSettings


@asynccontextmanager
async def initialize_database(database_url: str) -> AsyncGenerator[Database]:
    """Provision the database engine with startup/shutdown lifecycle.

    Application lifecycle health probes own connectivity checks. Constructing
    the engine must not make canonical source reads depend on PostgreSQL uptime.

    Args:
        database_url: Async SQLAlchemy database URL used to create the resource.

    Yields:
        Database: Initialized database resource for the application lifecycle.
    """
    database = Database(database_url=database_url)
    try:
        yield database
    finally:
        await database.shutdown()


def create_operational_readiness_cache(
    config: StatusCacheConfig,
) -> OperationalReadinessCache:
    """Create a process-local monotonic TTL readiness cache or no-op fallback.

    Args:
        config: Validated in-memory status cache settings.

    Returns:
        In-memory TTL or disabled operational-readiness cache.
    """
    if not config.cache_enabled:
        return NoopOperationalReadinessCache()
    return InMemoryOperationalReadinessCache(
        ttl_seconds=config.operational_readiness_ttl_seconds,
    )


def create_session(database: Database) -> AsyncSession:
    """Create a request-local async SQLAlchemy session from Database.

    Args:
        database: Initialized PostgreSQL database coordinator.

    Returns:
        Request-scoped or new AsyncSession.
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
    return SecretCipher.from_settings(settings)


def create_graph_signal_provider(
    reader: IObsidianGraphProjectionReader,
) -> IContextGraphSignalProvider:
    """Create Context graph evidence over the active PostgreSQL/Rust projection.

    Args:
        reader: PostgreSQL graph projection reader.

    Returns:
        Context graph signal provider.
    """
    return ObsidianGraphContextSignalService(reader=reader)


def create_graph_candidate_expansion_provider(
    reader: IObsidianGraphProjectionReader,
    selector: IObsidianGraphCandidateSelectionComputeProvider,
    session: AsyncSession,
) -> IContextGraphCandidateExpansionProvider:
    """Create the measured AUTO-only multi-hop graph expansion provider.

    Args:
        reader: PostgreSQL graph projection reader.
        selector: Native Rust graph candidate selection compute provider.
        session: Request-scoped SQLAlchemy async session.

    Returns:
        Context graph candidate expansion provider.
    """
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
    status_cache_config = providers.Singleton(StatusCacheConfig)
    maintenance_queue_config = providers.Singleton(MaintenanceQueueConfig)
    database = providers.Resource(
        initialize_database,
        database_url=database_config.provided.url,
    )
    operational_readiness_cache = providers.Singleton(
        create_operational_readiness_cache,
        config=status_cache_config,
    )
    operational_data_integrity_cache = providers.Singleton(
        OperationalDataIntegrityCache,
    )
    maintenance_job_submitter = providers.Resource(
        create_maintenance_job_submitter,
        database=database,
        config=maintenance_queue_config,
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
        session_rollback=db_session.provided.rollback,
    )
    operational_runtime_provenance_service = providers.Singleton(
        OperationalRuntimeProvenanceService,
        config=app_config,
    )
    operational_readiness_service = providers.Factory(
        create_operational_readiness_service,
        config=app_config,
        database=database,
        context_retrieval_runtime=memory.context_retrieval_runtime,
        obsidian_runtime=obsidian.obsidian_runtime,
        readiness_cache=operational_readiness_cache,
        data_integrity_cache=operational_data_integrity_cache,
        projection_integrity_service=obsidian.context_projection_integrity_service,
        runtime_provenance_service=operational_runtime_provenance_service,
        graph_projection_service=obsidian.graph_projection_rebuild_service,
    )
    memory_steward_compact_service = providers.Factory(
        MemoryStewardCompactService,
        context_readiness=memory.context_maintenance_service,
        compact_service=memory.memory_compact_service,
    )
