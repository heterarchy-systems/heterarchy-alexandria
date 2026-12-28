"""Startup, shutdown and durable PostgreSQL embedding recovery."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from threading import Event

import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.config_test_data import application_container
from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider
from tests.memory.context_services import temporary_database
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.main import _enqueue_embedding_recovery, _warm_embedding_provider, create_app
from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingDocument,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianChunkORM
from app.operations.domain.event_enum.maintenance_job_enums import MaintenanceJobStatus
from app.operations.infrastructure.maintenance_models import MaintenanceJobORM
from app.platform.lifecycle.provider_resolution import resolve_provider


class _GatedProvider(FakeEmbeddingProvider):
    """Hold external model work open while probing readiness or cancellation."""

    def __init__(self) -> None:
        super().__init__(dimensions=384)
        self.warmup_started = Event()
        self.allow_warmup_finish = Event()
        self.indexing_started = Event()

    def embed_query(self, text: str) -> list[float]:
        self.warmup_started.set()
        if not self.allow_warmup_finish.wait(timeout=5):
            raise TimeoutError("warmup gate was not released")
        return super().embed_query(text)

    def embed_documents(
        self, documents: Sequence[EmbeddingDocument]
    ) -> list[list[float]]:
        self.indexing_started.set()
        return super().embed_documents(documents)


def test_startup_embedding_warmup_cancellation_waits_for_provider_work() -> None:
    container = application_container(rag_vector_enabled=True)
    warmup_provider = _GatedProvider()

    async def scenario() -> None:
        task = asyncio.create_task(
            _warm_embedding_provider(container, container.embedding_config())
        )
        try:
            assert await asyncio.to_thread(warmup_provider.warmup_started.wait, 2)
            task.cancel()
            cancellation_dispatched = asyncio.Event()
            asyncio.get_running_loop().call_soon(cancellation_dispatched.set)
            await cancellation_dispatched.wait()
            assert not task.done()
            warmup_provider.allow_warmup_finish.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            warmup_provider.allow_warmup_finish.set()
            if not task.done():
                await asyncio.gather(task, return_exceptions=True)

    with container.memory.embedding_provider.override(
        providers.Object(warmup_provider)
    ):
        asyncio.run(scenario())


@pytest.mark.usefixtures("restore_default_app_wiring")
def test_startup_recovers_missing_vectors_once_without_blocking_ready(
    tmp_path: Path,
) -> None:
    """Readiness stays live during inference, then a healthy pass enqueues nothing."""
    vault = tmp_path / "vault"
    container = application_container(
        queue_enabled=True,
        rag_embedding_recovery_on_startup=True,
        obsidian_vault_path=str(vault),
        obsidian_vault_config_path=str(tmp_path / "vault-config.json"),
    )
    model = _GatedProvider()
    app = create_app(container)

    async def seed() -> None:
        async with temporary_database() as database, database.session() as session:
            await seed_obsidian_context(
                session,
                vault,
                note_id="cold",
                title="Cold start",
                body="Missing embedding.",
            )

    async def verify_recovery() -> None:
        await resolve_provider(container.init_resources)
        try:
            database = await resolve_provider(container.database)
            queue = await resolve_provider(container.maintenance_job_submitter)
            await _enqueue_embedding_recovery(container, database, queue)
            async with database.session() as session:
                states = await session.scalars(select(MaintenanceJobORM.status))
                assert states.all() == [MaintenanceJobStatus.SUCCEEDED.value]
                assert await session.scalar(
                    select(ObsidianChunkORM.embedding.is_not(None))
                )
        finally:
            await resolve_provider(container.shutdown_resources)

    asyncio.run(seed())
    with (
        container.memory.embedding_provider.override(providers.Object(model)),
        container.maintenance_memory.embedding_provider.override(
            providers.Object(model)
        ),
    ):
        with TestClient(app, base_url="http://localhost") as client:
            try:
                assert model.warmup_started.wait(timeout=3)
                assert client.get("/health/ready").status_code == 200
            finally:
                model.allow_warmup_finish.set()
            assert model.indexing_started.wait(timeout=5)
        asyncio.run(verify_recovery())
