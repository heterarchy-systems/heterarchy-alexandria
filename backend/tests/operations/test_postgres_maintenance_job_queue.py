"""Real PostgreSQL durability, SKIP LOCKED claim, fencing, DLQ, and worker tests."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import anyio
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from tests.config_test_data import (
    application_container,
    maintenance_queue_config_values,
)
from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.main import create_app
from app.memory.domain.entities.context_read_models import ContextReindexResult
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianChunkORM
from app.operations.application.maintenance_job_queue import (
    MaintenanceSubmissionRateLimitError,
)
from app.operations.domain.entities.maintenance_job import (
    ClaimedMaintenanceJob,
    EmbeddingReindexJobResult,
    MaintenanceJobRequest,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.operations.infrastructure.maintenance_models import MaintenanceJobORM
from app.operations.infrastructure.postgres_maintenance_job_queue import (
    PostgresMaintenanceJobQueue,
)
from app.operations.infrastructure.postgres_maintenance_worker_store import (
    PostgresMaintenanceJobWorkerStore,
)
from app.operations.workers.postgres_maintenance_worker import (
    _process_claimed_job,
    _worker_loop,
)
from app.platform.config.maintenance_config import MaintenanceQueueConfig
from app.platform.lifecycle.provider_resolution import resolve_provider
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.infrastructure.database import Database

pytestmark = pytest.mark.usefixtures("restore_default_app_wiring")


def _queue_config(**overrides: object) -> MaintenanceQueueConfig:
    defaults = maintenance_queue_config_values(
        batch_limit=100,
        lease_seconds=30.0,
        retry_delay_seconds=0.0,
        poll_interval_seconds=0.05,
    )
    return MaintenanceQueueConfig(_env_file=None, **(defaults | overrides))


def _request(
    *,
    requested_by: str = "operator",
    source_id: str = "vault-main",
    limit: int = 50,
    force: bool = False,
) -> MaintenanceJobRequest:
    return MaintenanceJobRequest(
        kind=MaintenanceJobKind.EMBEDDING_REINDEX,
        requested_by=requested_by,
        source_id=source_id,
        limit=limit,
        force=force,
    )


@pytest.mark.usefixtures("ahead_queue_clock")
def test_postgres_queue_enqueue_dedup_and_window_rate_limit() -> None:
    """Enqueue timing stays on PostgreSQL when the application clock leads by two minutes."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        config = _queue_config(
            dedup_cooldown_seconds=60,
            submission_limit=2,
            submission_window_seconds=60,
        )
        queue = PostgresMaintenanceJobQueue(database=database, config=config)
        worker_store = PostgresMaintenanceJobWorkerStore(
            database=database, config=config
        )
        try:
            first = await queue.enqueue(_request(source_id="src-1"))
            assert first.status is MaintenanceJobStatus.QUEUED
            assert first.deduplicated is False
            assert queue.wakeup_event.is_set() is True

            duplicate_active = await queue.enqueue(_request(source_id="src-1"))
            assert duplicate_active.job_id == first.job_id
            assert duplicate_active.deduplicated is True

            claimed = await worker_store.claim_next("worker-1")
            assert claimed is not None
            assert claimed.job.job_id == first.job_id
            assert await worker_store.complete_succeeded(
                job_id=first.job_id,
                attempt=claimed.attempt,
                lease_owner=claimed.lease_owner,
                result=EmbeddingReindexJobResult(scanned=4, updated=4, skipped=0),
            )

            duplicate_cooldown = await queue.enqueue(_request(source_id="src-1"))
            assert duplicate_cooldown.job_id == first.job_id
            assert duplicate_cooldown.deduplicated is True
            assert duplicate_cooldown.status is MaintenanceJobStatus.SUCCEEDED

            second = await queue.enqueue(_request(source_id="src-2"))
            assert second.deduplicated is False
            assert second.job_id != first.job_id

            with pytest.raises(MaintenanceSubmissionRateLimitError) as rate_err:
                await queue.enqueue(_request(source_id="src-3"))
            assert rate_err.value.retry_after_seconds >= 1

            batch = await queue.get_many((first.job_id, "unknown-job", second.job_id))
            assert batch[0] is not None and batch[0].job_id == first.job_id
            assert batch[1] is None
            assert batch[2] is not None and batch[2].job_id == second.job_id
        finally:
            await database.shutdown()

    anyio.run(scenario)


async def _retry_after_lock(
    database: Database, queue: PostgresMaintenanceJobQueue, job_id: str
) -> None:
    """Retry must sample the database clock after a competing writer releases the job."""
    blocked = text(
        "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
    )
    async with (
        asyncio.timeout(5),
        asyncio.TaskGroup() as group,
        database.session_factory().begin() as locker,
    ):
        await locker.get(MaintenanceJobORM, job_id, with_for_update=True)
        retry = group.create_task(
            queue.retry_dead_letter(job_id=job_id, dry_run=False, reason="recovered")
        )
        while not await locker.scalar(blocked):
            await asyncio.sleep(0.01)
        release_time = await locker.scalar(select(func.clock_timestamp()))
    assert retry.result().snapshot.available_at >= release_time


def test_postgres_worker_skip_locked_claim_and_fenced_lease_renewal() -> None:
    """FOR UPDATE SKIP LOCKED skips locked rows and claim closes its session before returning."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        config = _queue_config(lease_seconds=10.0)
        queue = PostgresMaintenanceJobQueue(database=database, config=config)
        worker_store = PostgresMaintenanceJobWorkerStore(
            database=database, config=config
        )
        try:
            job_one = await queue.enqueue(_request(source_id="skip-1"))
            job_two = await queue.enqueue(_request(source_id="skip-2"))

            async with (
                database.session_factory()() as lock_session,
                lock_session.begin(),
            ):
                locked = await lock_session.scalar(
                    select(MaintenanceJobORM)
                    .where(MaintenanceJobORM.job_id == job_one.job_id)
                    .with_for_update()
                )
                assert locked is not None
                claimed_while_first_locked = await worker_store.claim_next("worker-b")
                assert claimed_while_first_locked is not None
                assert claimed_while_first_locked.job.job_id == job_two.job_id
                assert claimed_while_first_locked.attempt == 1

            # Because claim_next committed and closed its session, an independent read sees RUNNING.
            persisted_two = await queue.get(job_two.job_id)
            assert persisted_two is not None
            assert persisted_two.status is MaintenanceJobStatus.RUNNING
            assert persisted_two.attempts == 1

            claimed_first = await worker_store.claim_next("worker-a")
            assert claimed_first is not None
            assert claimed_first.job.job_id == job_one.job_id

            assert await worker_store.claim_next("worker-c") is None

            assert (
                await worker_store.renew_lease(
                    job_id=job_two.job_id,
                    attempt=1,
                    lease_owner="worker-b",
                )
                is True
            )
            assert (
                await worker_store.renew_lease(
                    job_id=job_two.job_id,
                    attempt=1,
                    lease_owner="wrong-owner",
                )
                is False
            )
            assert (
                await worker_store.renew_lease(
                    job_id=job_two.job_id,
                    attempt=99,
                    lease_owner="worker-b",
                )
                is False
            )
        finally:
            await database.shutdown()

    anyio.run(scenario)


def test_postgres_worker_completion_by_wrong_owner_leaves_job_unchanged() -> None:
    """The right attempt is not enough to complete a job another worker owns."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        config = _queue_config(lease_seconds=10.0)
        queue = PostgresMaintenanceJobQueue(database=database, config=config)
        worker_store = PostgresMaintenanceJobWorkerStore(
            database=database, config=config
        )
        try:
            job = await queue.enqueue(_request(source_id="wrong-owner"))
            claimed = await worker_store.claim_next("worker-a")
            assert claimed is not None
            before = await queue.get(job.job_id)

            succeeded = await worker_store.complete_succeeded(
                job_id=job.job_id,
                attempt=claimed.attempt,
                lease_owner="worker-b",
                result=EmbeddingReindexJobResult(scanned=1, updated=1, skipped=0),
            )
            failed = await worker_store.complete_failed(
                job_id=job.job_id,
                attempt=claimed.attempt,
                lease_owner="worker-b",
                error_summary="not my job",
            )

            assert succeeded is False
            assert failed is None
            assert await queue.get(job.job_id) == before
            assert await worker_store.renew_lease(
                job_id=job.job_id, attempt=claimed.attempt, lease_owner="worker-a"
            )
        finally:
            await database.shutdown()

    anyio.run(scenario)


def test_postgres_worker_crash_lease_expiry_reclaim_fencing_and_dead_letter() -> None:
    """Expired RUNNING leases are reclaimed with incremented attempt, fencing out stale workers."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        config = _queue_config(max_attempts=2, lease_seconds=0.05)
        queue = PostgresMaintenanceJobQueue(database=database, config=config)
        worker_store = PostgresMaintenanceJobWorkerStore(
            database=database, config=config
        )
        try:
            enqueued = await queue.enqueue(_request(source_id="crash-lease"))

            claim_a = await worker_store.claim_next("worker-a")
            assert claim_a is not None
            assert claim_a.attempt == 1

            async def expire() -> None:
                async with database.session_factory().begin() as session:
                    row = await session.get(MaintenanceJobORM, enqueued.job_id)
                    assert row is not None
                    row.lease_expires_at = row.created_at

            await expire()
            assert not await worker_store.renew_lease(
                job_id=enqueued.job_id,
                attempt=claim_a.attempt,
                lease_owner=claim_a.lease_owner,
            )
            claim_b = await worker_store.claim_next("worker-b")
            assert claim_b is not None
            assert claim_b.job.job_id == enqueued.job_id
            assert claim_b.attempt == 2

            # Simulate the original worker resuming after the lease was reclaimed.
            pending: asyncio.Future[ContextReindexResult] = (
                asyncio.get_running_loop().create_future()
            )

            class SuspendedIndex:
                async def reindex_embeddings(
                    self, limit: int, force: bool
                ) -> ContextReindexResult:
                    return await pending

            container = application_container(queue_enabled=True)
            container.maintenance_memory.context_maintenance_service.override(
                providers.Object(SuspendedIndex())
            )
            async with asyncio.timeout(3):
                await _process_claimed_job(
                    claimed=claim_a,
                    config=config,
                    worker_store=worker_store,
                    database=database,
                    container=container,
                )
            assert pending.cancelled()

            # A stale attempt is fenced out even with the current owner: a worker keeps
            # its owner name when it reclaims its own expired job.
            assert (
                await worker_store.complete_succeeded(
                    job_id=enqueued.job_id,
                    attempt=1,
                    lease_owner=claim_b.lease_owner,
                    result=EmbeddingReindexJobResult(scanned=1, updated=1, skipped=0),
                )
                is False
            )
            assert (
                await worker_store.complete_failed(
                    job_id=enqueued.job_id,
                    attempt=1,
                    lease_owner=claim_b.lease_owner,
                    error_summary="stale failure",
                )
                is None
            )

            still_running = await queue.get(enqueued.job_id)
            assert still_running is not None
            assert still_running.status is MaintenanceJobStatus.RUNNING
            assert still_running.attempts == 2

            await expire()
            assert await worker_store.claim_next("worker-c") is None

            dead_lettered = await queue.get(enqueued.job_id)
            assert dead_lettered is not None
            assert dead_lettered.status is MaintenanceJobStatus.DEAD_LETTER
            assert dead_lettered.finished_at is not None
            assert dead_lettered.error_summary is not None
            await _retry_after_lock(database, queue, enqueued.job_id)
        finally:
            await database.shutdown()

    anyio.run(scenario)


@pytest.mark.parametrize("expire", [False, True])
def test_postgres_worker_waits_for_note_write_and_fences_batch_commits(
    tmp_path: Path,
    expire: bool,
) -> None:
    """Only a still-owned job may publish vectors after it waits for a note writer."""

    async def scenario() -> None:
        config = _queue_config(max_attempts=3, lease_seconds=10.0)
        container = application_container(
            queue_enabled=True,
            rag_vector_enabled=True,
            obsidian_vault_path=str(tmp_path / "vault"),
            obsidian_vault_config_path=str(tmp_path / "vault-config.json"),
        )
        container.maintenance_memory.context_maintenance_service.enable_async_mode()
        container.maintenance_memory.embedding_provider.override(
            providers.Object(
                FakeEmbeddingProvider(model_name="worker-wait-test", dimensions=384)
            )
        )
        await resolve_provider(container.init_resources)
        try:
            database: Database = await resolve_provider(container.database)
            coordinator: IndexMaintenanceCoordinator = await resolve_provider(
                container.index_maintenance_coordinator
            )
            queue = PostgresMaintenanceJobQueue(database=database, config=config)
            async with database.session() as session:
                await seed_obsidian_context(
                    session,
                    tmp_path / "vault",
                    note_id="waiting",
                    title="Pending",
                    body="Waiting for the writer.",
                )
            enqueued = await queue.enqueue(_request(source_id="concurrent-note-write"))
            write_entered = asyncio.Event()
            release_write = asyncio.Event()
            stop_event = asyncio.Event()

            class StopAfterClaim(PostgresMaintenanceJobWorkerStore):
                async def claim_next(
                    self, lease_owner: str
                ) -> ClaimedMaintenanceJob | None:
                    assert not stop_event.is_set(), "claimed another job after shutdown"
                    claimed = await super().claim_next(lease_owner)
                    stop_event.set()
                    return claimed

            async def active_note_write() -> None:
                async with coordinator.operation(
                    "obsidian_explicit_note_write",
                    wait=True,
                ):
                    write_entered.set()
                    await release_write.wait()

            async with asyncio.TaskGroup() as group:
                group.create_task(active_note_write())
                await write_entered.wait()
                worker = group.create_task(
                    _worker_loop(
                        worker_index=0,
                        stop_event=stop_event,
                        wakeup_event=queue.wakeup_event,
                        config=config,
                        worker_store=StopAfterClaim(database=database, config=config),
                        database=database,
                        container=container,
                    )
                )
                await stop_event.wait()
                while_blocked = await queue.get(enqueued.job_id)
                assert while_blocked is not None
                assert while_blocked.status is MaintenanceJobStatus.RUNNING
                assert while_blocked.attempts == 1
                assert not worker.done()
                if expire:
                    async with database.session_factory().begin() as session:
                        row = await session.get(MaintenanceJobORM, enqueued.job_id)
                        assert row is not None
                        row.lease_expires_at = row.created_at
                release_write.set()

            completed = await queue.get(enqueued.job_id)
            assert completed is not None
            async with database.session() as session:
                stored = await session.scalar(
                    select(ObsidianChunkORM.embedding_indexed_at)
                )
            assert (stored is None) == expire
            assert completed.status is (
                MaintenanceJobStatus.RUNNING
                if expire
                else MaintenanceJobStatus.SUCCEEDED
            )
            assert completed.attempts == 1
            assert completed.error_summary is None
        finally:
            await resolve_provider(container.shutdown_resources)

    anyio.run(scenario)


@pytest.mark.usefixtures("ahead_queue_clock")
def test_postgres_three_attempt_dead_letter_http_retry_and_in_process_worker(
    tmp_path: Path,
) -> None:
    """3 failures transition to DEAD_LETTER; HTTP dry-run/retry requeues and worker completes SUCCEEDED."""

    class _FakeMaintenanceService:
        async def reindex_embeddings(
            self,
            limit: int = 100,
            force: bool = False,
        ) -> ContextReindexResult:
            return ContextReindexResult(
                scanned=limit,
                updated=3,
                skipped=max(0, limit - 3),
                warnings=["ok-warning"] if force else [],
            )

    async def prepare_three_attempt_dead_letter() -> str:
        database = Database(database_url=os.environ["DATABASE_URL"])
        config = _queue_config(max_attempts=3, retry_delay_seconds=0.0)
        queue = PostgresMaintenanceJobQueue(database=database, config=config)
        worker_store = PostgresMaintenanceJobWorkerStore(
            database=database, config=config
        )
        try:
            job = await queue.enqueue(_request(source_id="three-strikes", limit=10))
            for expected_attempt, expected_status in (
                (1, MaintenanceJobStatus.RETRYING),
                (2, MaintenanceJobStatus.RETRYING),
                (3, MaintenanceJobStatus.DEAD_LETTER),
            ):
                claimed = await worker_store.claim_next("worker-fail")
                assert claimed is not None
                assert claimed.attempt == expected_attempt
                outcome = await worker_store.complete_failed(
                    job_id=job.job_id,
                    attempt=claimed.attempt,
                    lease_owner=claimed.lease_owner,
                    error_summary=f"RuntimeError: boom-{expected_attempt}",
                )
                assert outcome is expected_status
            return job.job_id
        finally:
            await database.shutdown()

    dead_job_id = anyio.run(prepare_three_attempt_dead_letter)

    fake_maintenance = _FakeMaintenanceService()
    app = create_app(
        application_container(
            queue_enabled=True,
            poll_interval_seconds=0.05,
            lease_seconds=10.0,
            retry_delay_seconds=0.0,
            obsidian_vault_path=str(tmp_path / "vault"),
            obsidian_vault_config_path=str(tmp_path / "vault-config.json"),
        )
    )
    with (
        app.state.container.maintenance_memory.context_maintenance_service.override(
            providers.Object(fake_maintenance)
        ),
        TestClient(app, base_url="http://localhost") as client,
    ):
        dlq_list = client.get("/operations/maintenance/dead-letters")
        assert dlq_list.status_code == 200
        entries = dlq_list.json()["entries"]
        assert len(entries) == 1
        assert entries[0]["job_id"] == dead_job_id
        assert entries[0]["status"] == "DEAD_LETTER"
        assert entries[0]["attempts"] == 3
        assert entries[0]["error_summary"] == "RuntimeError: boom-3"

        inspect_resp = client.get(f"/operations/maintenance/dead-letters/{dead_job_id}")
        assert inspect_resp.status_code == 200
        assert inspect_resp.json()["job_id"] == dead_job_id

        assert (
            client.get("/operations/maintenance/dead-letters/missing-id").status_code
            == 404
        )

        preview_resp = client.post(
            f"/operations/maintenance/dead-letters/{dead_job_id}/retry",
            json={"dry_run": True, "reason": "preview retry"},
        )
        assert preview_resp.status_code == 200
        assert preview_resp.json()["dry_run"] is True
        assert preview_resp.json()["status"] == "DEAD_LETTER"

        retry_resp = client.post(
            f"/operations/maintenance/dead-letters/{dead_job_id}/retry",
            json={"dry_run": False, "reason": "operator retry"},
        )
        assert retry_resp.status_code == 200
        assert retry_resp.json()["dry_run"] is False
        assert retry_resp.json()["status"] == "QUEUED"
        assert retry_resp.json()["job"]["attempts"] == 0

        # Also enqueue a fresh job via HTTP POST /operations/maintenance/embedding-reindex/jobs.
        enqueue_resp = client.post(
            "/operations/maintenance/embedding-reindex/jobs",
            json={
                "requested_by": "smoke-operator",
                "source_id": "fresh-http",
                "limit": 5,
                "force": True,
            },
        )
        assert enqueue_resp.status_code == 202
        fresh_job_id = enqueue_resp.json()["job_id"]

        # Poll both jobs until the in-process PostgreSQL worker completes them.
        deadline = time.monotonic() + 5.0
        final_jobs: dict[str, dict[str, object]] = {}
        while time.monotonic() < deadline:
            batch_resp = client.post(
                "/operations/maintenance/jobs/batch-status",
                json={"job_ids": [dead_job_id, fresh_job_id]},
            )
            assert batch_resp.status_code == 200
            by_id = {item["job_id"]: item for item in batch_resp.json()["jobs"]}
            if all(
                by_id[jid]["status"] == "SUCCEEDED"
                for jid in (dead_job_id, fresh_job_id)
            ):
                final_jobs = by_id
                break
            time.sleep(0.05)

        assert set(final_jobs) == {dead_job_id, fresh_job_id}
        assert final_jobs[dead_job_id]["attempts"] == 1
        assert final_jobs[dead_job_id]["result"] == {
            "scanned": 10,
            "updated": 3,
            "skipped": 7,
            "warnings": [],
        }
        assert final_jobs[fresh_job_id]["result"] == {
            "scanned": 5,
            "updated": 3,
            "skipped": 2,
            "warnings": ["ok-warning"],
        }

        queue_status = client.get("/operations/maintenance/queue/status")
        assert queue_status.status_code == 200
        assert queue_status.json() == {
            "queued": 0,
            "running": 0,
            "retrying": 0,
            "succeeded": 2,
            "dead_letter": 0,
            "pending": 0,
        }

        # Retrying a SUCCEEDED job must fail closed with 409 Conflict.
        conflict_resp = client.post(
            f"/operations/maintenance/dead-letters/{dead_job_id}/retry",
            json={"dry_run": False, "reason": "stale retry"},
        )
        assert conflict_resp.status_code == 409
