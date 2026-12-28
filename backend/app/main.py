"""Backend application entrypoint for heterarchy-alexandria."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from app.connections.interface.routers.connection_hub_router import (
    router as connection_hub_router,
)
from app.container import ApplicationContainer
from app.mcp_server.http_auth_factory import build_mcp_http_auth_gate
from app.mcp_server.http_mount import (
    MCP_HTTP_MOUNT_PATH,
    McpHttpMount,
    mcp_streamable_http_lifespan,
)
from app.mcp_server.interface.routers.protected_resource_metadata_router import (
    router as protected_resource_metadata_router,
)
from app.mcp_server.local_oauth.runtime import build_local_mcp_oauth_runtime
from app.mcp_server.type_validate.oauth.config_contracts import LocalOAuth2Settings
from app.memory.application.contexts.embedding.context_embedding_maintenance_service import (
    ContextEmbeddingMaintenanceService,
)
from app.memory.infrastructure.providers.artifact_cache.artifact_session import (
    ArtifactCache,
)
from app.memory.infrastructure.providers.native_fastembed_embedding_provider import (
    NativeFastEmbedEmbeddingProvider,
)
from app.memory.interface.routers.context_recall_router import (
    router as context_recall_router,
)
from app.memory.interface.routers.context_retrieval_router import (
    router as context_retrieval_router,
)
from app.memory.interface.routers.memory_compact_router import (
    router as memory_compact_router,
)
from app.memory.interface.routers.memory_review_router import (
    router as memory_review_router,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    IObsidianGraphProjectionReader,
)
from app.obsidian.interface.routers.obsidian_router import router as obsidian_router
from app.operations.application.maintenance_job_queue import (
    MaintenanceQueueUnavailableError,
)
from app.operations.interface.routers.maintenance.jobs_router import (
    router as maintenance_jobs_router,
)
from app.operations.interface.routers.operational_readiness_router import (
    router as operational_readiness_router,
)
from app.operations.workers.postgres_maintenance_worker import (
    maintenance_worker_lifespan,
)
from app.platform.composition.in_process_mcp_backend_gateway import (
    InProcessMcpBackendGateway,
)
from app.platform.composition.operations import (
    DisabledMaintenanceQueue,
    MaintenanceQueueState,
)
from app.platform.config.memory_config import EmbeddingConfig
from app.platform.health_router import install_health_routes
from app.platform.lifecycle.lifecycle_enums import LifecycleStatus
from app.platform.lifecycle.provider_resolution import resolve_provider
from app.platform.lifecycle.state import LifecycleState
from app.platform.lifecycle.termination_signal import stop_on_termination_signal
from app.platform.logging.formatter.config import configure_logging
from app.platform.middleware.database_session import install_database_session_middleware
from app.platform.middleware.public_surface_access import (
    install_public_surface_access_middleware,
)
from app.platform.middleware.request_logging import install_request_logging_middleware
from app.platform.middleware.status_cache import install_status_cache_middleware
from app.shared.exceptions.obsidian_exceptions import ObsidianGraphUnavailableError
from app.shared.infrastructure.critical_task import run_critical_sync
from app.shared.infrastructure.database import Database

logger = logging.getLogger(__name__)


def _has_cached_native_model(
    container: ApplicationContainer,
    embedding_config: EmbeddingConfig,
) -> bool:
    """Check whether the local artifact cache already holds a model snapshot.

    Returns:
        True when a pinned model snapshot reference exists on disk.
    """
    artifact_config = container.memory.embedding_model_artifact_config()
    if artifact_config.hf_home is not None:
        selected = artifact_config.hf_home
    elif embedding_config.rag_embedding_cache_dir is not None:
        if not embedding_config.rag_embedding_cache_dir.strip():
            return False
        selected = Path(embedding_config.rag_embedding_cache_dir)
    else:
        selected = artifact_config.fallback_cache_dir
    cache_root = selected.resolve(strict=False)
    with ArtifactCache(cache_root) as cache:
        return cache.references.read_reference() is not None


def _warmup_embedding_provider_sync(
    container: ApplicationContainer,
    embedding_config: EmbeddingConfig,
) -> bool:
    """Pre-warm the configured embedding session off the asyncio event loop.

    Returns:
        True when provider warmup ran; False when skipped.
    """
    provider = container.memory.embedding_provider()
    if provider is None:
        return False
    if isinstance(
        provider, NativeFastEmbedEmbeddingProvider
    ) and not _has_cached_native_model(container, embedding_config):
        return False
    provider.embed_query("warmup")
    return True


async def _startup_background_warmup_and_recovery(
    container: ApplicationContainer,
    database: Database,
    maintenance_queue_state: MaintenanceQueueState,
    embedding_config: EmbeddingConfig,
) -> None:
    """Run each optional startup stage; a failed stage never blocks the next."""
    await _warm_graph_projection(container, database)
    if embedding_config.rag_vector_enabled:
        await _warm_embedding_provider(container, embedding_config)
    if embedding_config.rag_embedding_recovery_on_startup:
        await _enqueue_embedding_recovery(container, database, maintenance_queue_state)


async def _warm_graph_projection(
    container: ApplicationContainer, database: Database
) -> None:
    """Load the persisted graph projection before the first recall needs it."""
    try:
        async with database.request_session() as session:
            try:
                graph_projection_reader: IObsidianGraphProjectionReader = (
                    await resolve_provider(container.graph_projection_reader)
                )
                projection_state = await graph_projection_reader.state()
            finally:
                await session.rollback()
        logger.info(
            "startup graph projection warmup completed",
            extra={
                "event": "startup_graph_projection_warmup_completed",
                "attributes": {
                    "initialized": projection_state.initialized,
                    "run_id": projection_state.run_id,
                },
            },
        )
    except (
        ObsidianGraphUnavailableError,
        OSError,
        RuntimeError,
        SQLAlchemyError,
        ValueError,
    ):
        logger.warning(
            "startup graph projection warmup failed",
            extra={"event": "startup_graph_projection_warmup_failed"},
            exc_info=True,
        )


async def _warm_embedding_provider(
    container: ApplicationContainer, embedding_config: EmbeddingConfig
) -> None:
    """Load the ONNX session off the event loop."""
    try:
        warmed = await run_critical_sync(
            partial(_warmup_embedding_provider_sync, container, embedding_config)
        )
        if warmed:
            logger.info(
                "startup embedding provider warmup completed",
                extra={"event": "startup_embedding_warmup_completed"},
            )
    except OSError, RuntimeError, ValueError:
        logger.warning(
            "startup embedding provider warmup failed",
            extra={"event": "startup_embedding_warmup_failed"},
            exc_info=True,
        )


async def _enqueue_embedding_recovery(
    container: ApplicationContainer,
    database: Database,
    maintenance_queue_state: MaintenanceQueueState,
) -> None:
    """Queue a reindex when stored embeddings are missing or stale."""
    try:
        async with database.request_session():
            context_maintenance_service: ContextEmbeddingMaintenanceService = (
                await resolve_provider(container.memory.context_maintenance_service)
            )
            health = await context_maintenance_service.rag_health_with_index_status()
            needs_reindex = any(
                source.missing_rows > 0 or source.stale_rows > 0
                for source in health.source_statuses
            )
        if needs_reindex:
            if isinstance(maintenance_queue_state, DisabledMaintenanceQueue):
                logger.warning(
                    "startup embedding recovery skipped because maintenance queue is disabled",
                    extra={"event": "startup_embedding_recovery_skipped_disabled"},
                )
            else:
                snapshot = (
                    await maintenance_queue_state.queue.enqueue_auto_embedding_reindex()
                )
                logger.info(
                    "startup embedding recovery enqueued",
                    extra={
                        "event": "startup_embedding_recovery_enqueued",
                        "attributes": {
                            "job_id": snapshot.job_id,
                            "deduplicated": snapshot.deduplicated,
                        },
                    },
                )
    except MaintenanceQueueUnavailableError, OSError, RuntimeError, SQLAlchemyError:
        logger.exception(
            "startup embedding recovery failed",
            extra={"event": "startup_embedding_recovery_failed"},
        )


def _docs_urls(app_env: str) -> tuple[str | None, str | None, str | None]:
    """Return docs endpoint paths based on the current environment."""
    if app_env == "local":
        return "/docs", "/redoc", "/openapi.json"
    return None, None, None


def create_app(container: ApplicationContainer) -> FastAPI:
    """Build the FastAPI application and wire core runtime dependencies."""
    lifecycle = LifecycleState()
    app_config = container.app_config()
    mcp_config = container.mcp_config()
    auth_settings = mcp_config.auth_settings()
    embedding_config = container.embedding_config()
    # Validate every service feature before serving, without opening resources.
    container.vault_config()
    container.mcp_api_config()
    if app_config.app_env != "local" or isinstance(auth_settings, LocalOAuth2Settings):
        container.secret_cipher()
    container.memory.context_retrieval_runtime.enable_async_mode()
    container.memory.context_search_service.enable_async_mode()
    container.memory.context_maintenance_service.enable_async_mode()
    container.maintenance_memory.context_maintenance_service.enable_async_mode()
    container.memory.context_embedding_service.enable_async_mode()
    container.memory.note_reader.enable_async_mode()
    container.memory.project_memory_review.enable_async_mode()
    container.obsidian.obsidian_runtime.enable_async_mode()
    container.obsidian.note_service.enable_async_mode()
    container.obsidian.note_reader.enable_async_mode()
    container.obsidian.note_repair_service.enable_async_mode()
    container.obsidian.note_body_patcher.enable_async_mode()
    container.obsidian.vault_lifecycle_service.enable_async_mode()
    container.obsidian.vault_move_service.enable_async_mode()
    mcp_mount = McpHttpMount(build_mcp_http_auth_gate(auth_settings))

    async def refresh_dependency_health() -> None:
        """Refresh dependency health before serving readiness requests."""
        if lifecycle.snapshot().status is LifecycleStatus.STOPPING:
            return
        database = await resolve_provider(container.database)
        lifecycle.report_database(reachable=await database.ping())

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        """Start and stop shared application resources.

        Args:
            _app: Active FastAPI app instance.

        Yields:
            None while the application is running.
        """
        configure_logging(app_config)
        embedding_recovery_task: asyncio.Task[None] | None = None
        try:
            await resolve_provider(container.init_resources)
            database = await resolve_provider(container.database)
            maintenance_queue_state: MaintenanceQueueState = await resolve_provider(
                container.maintenance_job_submitter
            )
            local_oauth_runtime = None
            if isinstance(auth_settings, LocalOAuth2Settings):
                secret_cipher = container.secret_cipher()
                local_oauth_runtime = build_local_mcp_oauth_runtime(
                    config=auth_settings,
                    database=database,
                    secret_cipher=secret_cipher,
                )
            app.state.local_mcp_oauth_runtime = local_oauth_runtime
            embedding_recovery_task = asyncio.create_task(
                _startup_background_warmup_and_recovery(
                    container=container,
                    database=database,
                    maintenance_queue_state=maintenance_queue_state,
                    embedding_config=embedding_config,
                ),
                name="alexandria-startup-warmup-and-recovery",
            )
            lifecycle.mark_running()
            await refresh_dependency_health()
            mcp_gateway = InProcessMcpBackendGateway(
                read_project=mcp_config.mcp_read_project,
                container=container,
                database=database,
            )
            stop_event = asyncio.Event()
            async with (
                mcp_streamable_http_lifespan(
                    gateway=mcp_gateway,
                    transport_host=mcp_config.mcp_transport_host,
                    local_oauth_runtime=local_oauth_runtime,
                ) as (mcp_app, close_subscriptions),
                maintenance_worker_lifespan(
                    stop_event=stop_event,
                    config=container.maintenance_queue_config(),
                    database=database,
                    container=container,
                    queue_state=maintenance_queue_state,
                ),
            ):

                def begin_drain() -> None:
                    lifecycle.mark_stopping()
                    stop_event.set()
                    close_subscriptions()

                with stop_on_termination_signal(begin_drain):
                    mcp_mount.set_app(mcp_app)
                    try:
                        yield
                    finally:
                        begin_drain()
                        mcp_mount.set_app(None)
        finally:
            lifecycle.mark_stopping()
            app.state.local_mcp_oauth_runtime = None
            try:
                if embedding_recovery_task is not None:
                    embedding_recovery_task.cancel()
                    (recovery_result,) = await asyncio.gather(
                        embedding_recovery_task, return_exceptions=True
                    )
                    if isinstance(recovery_result, BaseException) and not isinstance(
                        recovery_result, asyncio.CancelledError
                    ):
                        raise recovery_result
            finally:
                await resolve_provider(container.shutdown_resources)

    docs_url, redoc_url, openapi_url = _docs_urls(app_config.app_env)
    app = FastAPI(
        title="heterarchy-alexandria API",
        lifespan=lifespan,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        version=app_config.app_version,
    )

    app.state.lifecycle = lifecycle
    app.state.container = container
    app.state.app_config = app_config
    app.state.mcp_config = mcp_config
    app.state.local_mcp_oauth_runtime = None

    async def resolve_database() -> Database:
        """Resolve the lifecycle-owned database resource for request middleware."""
        return await resolve_provider(container.database)

    container.wire()

    install_database_session_middleware(app, resolve_database=resolve_database)
    install_status_cache_middleware(app, container.status_cache_config())
    install_public_surface_access_middleware(app)
    install_request_logging_middleware(app, logger=logger)
    install_health_routes(
        app,
        lifecycle=lifecycle,
        refresh_dependency_health=refresh_dependency_health,
    )
    app.include_router(protected_resource_metadata_router)
    app.include_router(connection_hub_router)
    app.include_router(context_retrieval_router)
    app.include_router(memory_review_router)
    app.include_router(context_recall_router)
    app.include_router(memory_compact_router)
    app.include_router(obsidian_router)
    app.include_router(operational_readiness_router)
    app.include_router(maintenance_jobs_router)

    @app.get("/")
    def root() -> dict[str, str]:
        """Return service metadata for quick readiness checks.

        Returns:
            Service metadata object.
        """
        return {
            "service": app_config.app_name,
            "version": app_config.app_version,
            "status": "ok",
        }

    app.mount(MCP_HTTP_MOUNT_PATH, mcp_mount)
    return app


app = create_app(ApplicationContainer())


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
