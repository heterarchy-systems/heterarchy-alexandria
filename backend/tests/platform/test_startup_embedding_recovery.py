"""Application startup provider pre-warmup and durable PG recovery enqueue contracts."""

from __future__ import annotations

import os
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import anyio
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from tests.config_test_data import application_container

from app.main import app as default_app, create_app
from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.domain.entities.context_read_models import (
    ContextEmbeddingSourceStatus,
    RagDependencyHealth,
)
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.obsidian.containers import _build_context_reindex_hook
from app.operations.application.maintenance_job_queue import MaintenanceJobSubmitter
from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterRetryResult,
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
    MaintenanceQueueSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.shared.infrastructure.database import Database

_ROUTER_PACKAGES = [
    "app.connections.interface.routers",
    "app.memory.interface.routers",
    "app.obsidian.interface.routers",
    "app.operations.interface.routers",
]


class _GatedWarmupEmbeddingProvider(EmbeddingProvider):
    """Spy embedding provider holding warmup open until test readiness passes."""

    def __init__(self) -> None:
        self.warmup_started = Event()
        self.allow_warmup_finish = Event()
        self.queries: list[str] = []

    @property
    def provider_name(self) -> str:
        return "fake-warmup"

    @property
    def model_name(self) -> str:
        return "fake-model"

    @property
    def dimensions(self) -> int:
        return 4

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[0.5, 0.5, 0.5, 0.5] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        self.warmup_started.set()
        if not self.allow_warmup_finish.wait(timeout=5):
            raise TimeoutError("warmup gate was not released")
        return [0.5, 0.5, 0.5, 0.5]


class _SpyMaintenanceJobSubmitter(MaintenanceJobSubmitter):
    """Record startup durable auto-embedding enqueue calls."""

    def __init__(self) -> None:
        self.enqueued = Event()
        self.auto_enqueue_sources: list[str] = []

    async def enqueue_auto_embedding_reindex(
        self,
        source_id: str = "obsidian_vault",
    ) -> MaintenanceJobSnapshot | None:
        self.auto_enqueue_sources.append(source_id)
        now = datetime.now(UTC)
        snapshot = MaintenanceJobSnapshot(
            job_id="startup-auto-job",
            kind=MaintenanceJobKind.EMBEDDING_REINDEX,
            status=MaintenanceJobStatus.QUEUED,
            requested_by="auto-note-mutation",
            source_id=source_id,
            limit=250,
            force=False,
            attempts=0,
            max_attempts=3,
            submitted_at=now,
            available_at=now,
            deduplicated=False,
        )
        self.enqueued.set()
        return snapshot

    async def enqueue(self, request: MaintenanceJobRequest) -> MaintenanceJobSnapshot:
        raise AssertionError(f"unexpected manual enqueue: {request}")

    async def retry_dead_letter(
        self,
        job_id: str,
        *,
        dry_run: bool,
        reason: str,
    ) -> MaintenanceDeadLetterRetryResult:
        raise AssertionError(
            f"unexpected retry_dead_letter: {job_id} {dry_run} {reason}"
        )

    async def get(self, job_id: str) -> MaintenanceJobSnapshot | None:
        del job_id
        return None

    async def get_many(
        self, job_ids: tuple[str, ...]
    ) -> tuple[MaintenanceJobSnapshot | None, ...]:
        return tuple(None for _ in job_ids)

    async def queue_status(self) -> MaintenanceQueueSnapshot:
        return MaintenanceQueueSnapshot(
            queued=0,
            running=0,
            retrying=0,
            succeeded=0,
            dead_letter=0,
            pending=0,
        )

    async def list_dead_letters(
        self, limit: int = 50
    ) -> tuple[MaintenanceJobSnapshot, ...]:
        del limit
        return ()


class _FakeContextMaintenanceService:
    """Stub maintenance health reader reporting configurable missing/stale rows."""

    def __init__(self, *, missing_rows: int, stale_rows: int = 0) -> None:
        self._missing_rows = missing_rows
        self._stale_rows = stale_rows
        self.checked = Event()

    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        self.checked.set()
        return RagDependencyHealth(
            fts=RagHealthState.HEALTHY,
            vector=RagHealthState.HEALTHY,
            embedding=RagHealthState.HEALTHY,
            default_strategy=RagStrategy.HYBRID,
            model_name="fake-model",
            dimensions=4,
            fingerprint={"provider": "fake"},
            warnings=(),
            source_statuses=(
                ContextEmbeddingSourceStatus(
                    source_name="obsidian_vault",
                    status=RagHealthState.HEALTHY,
                    total_rows=10,
                    current_rows=10 - self._missing_rows - self._stale_rows,
                    stale_rows=self._stale_rows,
                    missing_rows=self._missing_rows,
                    current_fingerprint={"provider": "fake"},
                    stored_fingerprints=({"provider": "fake"},),
                ),
            ),
        )


def test_create_app_warms_provider_and_enqueues_durable_recovery_without_blocking_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup background hook warms the embedding session off-loop and enqueues durable PG recovery."""
    database_url = os.environ["DATABASE_URL"]

    async def prepare_database() -> None:
        database = Database(database_url=database_url, create_schema=True)
        await database.initialize()
        await database.shutdown()

    anyio.run(prepare_database)
    monkeypatch.setenv("DATABASE_URL", database_url)
    container = application_container(
        rag_vector_enabled=True,
        rag_embedding_recovery_on_startup=True,
        obsidian_vault_path=str(tmp_path / "vault"),
        obsidian_vault_config_path=str(tmp_path / "vault-config.json"),
    )
    app = create_app(container)
    warmup_provider = _GatedWarmupEmbeddingProvider()
    maintenance_health = _FakeContextMaintenanceService(missing_rows=2)
    submitter = _SpyMaintenanceJobSubmitter()

    async def resolve_maintenance_health() -> _FakeContextMaintenanceService:
        return maintenance_health

    try:
        with (
            app.state.container.memory.embedding_provider.override(
                providers.Object(warmup_provider)
            ),
            app.state.container.memory.context_maintenance_service.override(
                providers.Coroutine(resolve_maintenance_health)
            ),
            app.state.container.maintenance_job_submitter.override(
                providers.Object(submitter)
            ),
            TestClient(app) as client,
        ):
            assert warmup_provider.warmup_started.wait(timeout=2)
            ready_response = client.get("/health/ready")
            assert ready_response.status_code == 200
            warmup_provider.allow_warmup_finish.set()
            assert submitter.enqueued.wait(timeout=2)
    finally:
        warmup_provider.allow_warmup_finish.set()
        default_app.state.container.wire(packages=_ROUTER_PACKAGES)

    assert warmup_provider.queries == ["warmup"]
    assert submitter.auto_enqueue_sources == ["obsidian_vault"]


def test_create_app_skips_startup_enqueue_when_no_missing_or_stale_embeddings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Healthy startup embedding status skips creating a no-op maintenance_jobs row."""
    database_url = os.environ["DATABASE_URL"]
    monkeypatch.setenv("DATABASE_URL", database_url)
    container = application_container(
        rag_vector_enabled=False,
        rag_embedding_recovery_on_startup=True,
        obsidian_vault_path=str(tmp_path / "vault"),
        obsidian_vault_config_path=str(tmp_path / "vault-config.json"),
    )
    app = create_app(container)
    maintenance_health = _FakeContextMaintenanceService(missing_rows=0, stale_rows=0)
    submitter = _SpyMaintenanceJobSubmitter()

    async def resolve_maintenance_health() -> _FakeContextMaintenanceService:
        return maintenance_health

    try:
        with (
            app.state.container.memory.context_maintenance_service.override(
                providers.Coroutine(resolve_maintenance_health)
            ),
            app.state.container.maintenance_job_submitter.override(
                providers.Object(submitter)
            ),
            TestClient(app) as client,
        ):
            assert client.get("/health/ready").status_code == 200
            assert maintenance_health.checked.wait(timeout=2)
    finally:
        default_app.state.container.wire(packages=_ROUTER_PACKAGES)

    assert submitter.auto_enqueue_sources == []


def test_obsidian_context_reindex_hook_delegates_to_on_chunks_mutated() -> None:
    """Vault reindex embedding hook delegates directly to the durable mutation callback."""
    calls: list[str] = []

    async def on_chunks_mutated() -> None:
        calls.append("enqueued")

    assert (
        _build_context_reindex_hook(enabled=False, on_chunks_mutated=on_chunks_mutated)
        is None
    )
    assert _build_context_reindex_hook(enabled=True, on_chunks_mutated=None) is None

    hook = _build_context_reindex_hook(
        enabled=True,
        on_chunks_mutated=on_chunks_mutated,
    )
    assert hook is not None

    async def invoke() -> None:
        await hook(("note-1", "note-2"))

    anyio.run(invoke)
    assert calls == ["enqueued"]
