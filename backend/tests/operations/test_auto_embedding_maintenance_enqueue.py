"""PostgreSQL auto-enqueue coalescing, follow-up scheduling, and note-mutation hooks."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from pathlib import Path
from typing import cast

import anyio
from tests.contract_builder import build
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSaveNote,
    ObsidianVaultMoveApplyRequest,
    ObsidianVaultMoveRequest,
    ObsidianWriteNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianFrontmatterMode,
    ObsidianWriteMatchBy,
    ObsidianWriteMode,
    ObsidianWriteOperation,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.operations.application.maintenance_job_queue import (
    MaintenanceJobSubmitter,
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    EmbeddingReindexJobResult,
    MaintenanceDeadLetterRetryResult,
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
    MaintenanceQueueSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobStatus,
)
from app.operations.infrastructure.postgres_maintenance_job_queue import (
    PostgresMaintenanceJobQueue,
)
from app.operations.infrastructure.postgres_maintenance_worker_store import (
    PostgresMaintenanceJobWorkerStore,
)
from app.platform.composition.operations import (
    DisabledMaintenanceQueue,
    EnabledMaintenanceQueue,
    create_auto_embedding_mutation_hook,
    noop_chunk_mutation_hook,
)
from app.platform.config.maintenance_config import MaintenanceQueueConfig
from app.shared.compute.native_text_hashing import hash_text
from app.shared.infrastructure.database import Database


def _auto_queue_config(**overrides: object) -> MaintenanceQueueConfig:
    defaults: dict[str, object] = {
        "queue_enabled": True,
        "embedding_threads": 1,
        "worker_concurrency": 1,
        "batch_limit": 120,
        "max_attempts": 3,
        "lease_seconds": 30.0,
        "retry_delay_seconds": 0.0,
        "poll_interval_seconds": 20.0,
        "dedup_cooldown_seconds": 60,
        "submission_limit": 1,
        "submission_window_seconds": 60,
    }
    return MaintenanceQueueConfig(_env_file=None, **(defaults | overrides))


class _FailingAutoSubmitter(MaintenanceJobSubmitter):
    """Simulate a transient PostgreSQL queue outage during a note write."""

    def __init__(self) -> None:
        self.calls = 0

    async def enqueue(self, request: MaintenanceJobRequest) -> MaintenanceJobSnapshot:
        del request
        raise AssertionError("not called")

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

    async def retry_dead_letter(
        self,
        job_id: str,
        *,
        dry_run: bool,
        reason: str,
    ) -> MaintenanceDeadLetterRetryResult:
        del job_id, dry_run, reason
        raise AssertionError("not called")

    async def enqueue_auto_embedding_reindex(self) -> MaintenanceJobSnapshot:
        self.calls += 1
        raise MaintenanceQueueUnavailableError("queue offline")


def test_auto_embedding_enqueue_coalesces_bursts_and_queues_followups() -> None:
    """Auto-enqueue coalesces QUEUED bursts, queues follow-ups on RUNNING/SUCCEEDED, and wakes delayed."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        config = _auto_queue_config(
            batch_limit=120,
            dedup_cooldown_seconds=60,
            submission_limit=1,
            submission_window_seconds=60,
        )
        queue = PostgresMaintenanceJobQueue(database=database, config=config)
        worker_store = PostgresMaintenanceJobWorkerStore(
            database=database, config=config
        )
        try:
            burst = await asyncio.gather(
                *(queue.enqueue_auto_embedding_reindex() for _ in range(5))
            )
            snapshots = [item for item in burst if item is not None]
            assert len(snapshots) == 5
            job_ids = {item.job_id for item in snapshots}
            assert len(job_ids) == 1
            created = [item for item in snapshots if not item.deduplicated]
            deduped = [item for item in snapshots if item.deduplicated]
            assert len(created) == 1
            assert len(deduped) == 4

            first = created[0]
            assert first.requested_by == "auto-note-mutation"
            assert first.limit == 120
            assert first.force is False
            assert first.status is MaintenanceJobStatus.QUEUED
            assert first.available_at - first.submitted_at >= timedelta(
                milliseconds=240
            )

            # Before the 250ms commit window elapses, wakeup_event is unset and claim skips it.
            assert queue.wakeup_event.is_set() is False
            assert await worker_store.claim_next("worker-auto") is None

            await asyncio.sleep(0.28)
            assert queue.wakeup_event.is_set() is True

            claimed_first = await worker_store.claim_next("worker-auto")
            assert claimed_first is not None
            assert claimed_first.job.job_id == first.job_id

            # Mutation arriving while first job is RUNNING must queue one follow-up pass.
            queue.wakeup_event.clear()
            followup = await queue.enqueue_auto_embedding_reindex()
            assert followup is not None
            assert followup.deduplicated is False
            assert followup.job_id != first.job_id
            assert followup.status is MaintenanceJobStatus.QUEUED

            # A second mutation while that follow-up is QUEUED coalesces into the follow-up.
            coalesced_followup = await queue.enqueue_auto_embedding_reindex()
            assert coalesced_followup is not None
            assert coalesced_followup.deduplicated is True
            assert coalesced_followup.job_id == followup.job_id

            assert await worker_store.complete_succeeded(
                job_id=first.job_id,
                attempt=claimed_first.attempt,
                lease_owner=claimed_first.lease_owner,
                result=EmbeddingReindexJobResult(scanned=2, updated=2, skipped=0),
            )
            await asyncio.sleep(0.28)
            assert queue.wakeup_event.is_set() is True

            claimed_followup = await worker_store.claim_next("worker-auto")
            assert claimed_followup is not None
            assert claimed_followup.job.job_id == followup.job_id
            assert await worker_store.complete_succeeded(
                job_id=followup.job_id,
                attempt=claimed_followup.attempt,
                lease_owner=claimed_followup.lease_owner,
                result=EmbeddingReindexJobResult(scanned=1, updated=1, skipped=0),
            )

            # Immediately after SUCCEEDED (inside 60s cooldown & rate-limit window), a new write queues a job.
            queue.wakeup_event.clear()
            after_succeeded = await queue.enqueue_auto_embedding_reindex()
            assert after_succeeded is not None
            assert after_succeeded.deduplicated is False
            assert after_succeeded.job_id not in {first.job_id, followup.job_id}
            assert after_succeeded.status is MaintenanceJobStatus.QUEUED
            await asyncio.sleep(0.28)
            assert queue.wakeup_event.is_set() is True
        finally:
            await database.shutdown()

    anyio.run(scenario)


def test_auto_embedding_mutation_hook_is_best_effort_and_fires_on_obsidian_mutations(
    tmp_path: Path,
) -> None:
    """The hook swallows queue errors, and Obsidian mutations trigger callback."""

    async def scenario() -> None:
        assert (
            create_auto_embedding_mutation_hook(DisabledMaintenanceQueue())
            is noop_chunk_mutation_hook
        )

        failing = _FailingAutoSubmitter()
        best_effort_hook = create_auto_embedding_mutation_hook(
            EnabledMaintenanceQueue(queue=cast(PostgresMaintenanceJobQueue, failing))
        )
        await best_effort_hook()
        assert failing.calls == 1

        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        mutation_notifications = 0

        async def record_mutation() -> None:
            nonlocal mutation_notifications
            mutation_notifications += 1

        try:
            vault_dir = tmp_path / "vault"
            (vault_dir / "Alexandria").mkdir(parents=True, exist_ok=True)
            runtime = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=session),
                vault_path=str(vault_dir),
                on_chunks_mutated=record_mutation,
            )

            saved = await save_note(
                runtime.notes,
                build(
                    ObsidianSaveNote,
                    title="Auto Embed Target",
                    body="# Auto Embed Target\n\nInitial paragraph.",
                    alexandria_type=AlexandriaNoteType.JOB_PLAN,
                    project="auto-embed-tests",
                ),
            )
            assert mutation_notifications == 1

            write_command = ObsidianWriteNote(
                note=ObsidianSaveNote(
                    note_id=saved.note_id,
                    relative_path=saved.relative_path,
                    title="Auto Embed Target",
                    body="# Auto Embed Target\n\nUpdated paragraph.",
                    alexandria_type=AlexandriaNoteType.JOB_PLAN,
                    project="auto-embed-tests",
                    expected_content_hash=saved.content_hash,
                ),
                write_mode=ObsidianWriteMode.UPDATE,
                match_by=ObsidianWriteMatchBy.NOTE_ID,
                frontmatter_mode=ObsidianFrontmatterMode.MERGE,
                provided_fields=None,
            )
            updated = await runtime.notes.write_note(write_command)
            assert updated.operation is ObsidianWriteOperation.UPDATED
            assert mutation_notifications == 2

            # Repeating the exact same write_note produces UNCHANGED and must NOT enqueue work.
            unchanged_command = ObsidianWriteNote(
                note=ObsidianSaveNote(
                    note_id=saved.note_id,
                    relative_path=saved.relative_path,
                    title="Auto Embed Target",
                    body="# Auto Embed Target\n\nUpdated paragraph.",
                    alexandria_type=AlexandriaNoteType.JOB_PLAN,
                    project="auto-embed-tests",
                    expected_content_hash=updated.note.content_hash,
                ),
                write_mode=ObsidianWriteMode.UPDATE,
                match_by=ObsidianWriteMatchBy.NOTE_ID,
                frontmatter_mode=ObsidianFrontmatterMode.MERGE,
                provided_fields=None,
            )
            unchanged = await runtime.notes.write_note(unchanged_command)
            assert unchanged.operation is ObsidianWriteOperation.UNCHANGED
            assert mutation_notifications == 2

            note_file = vault_dir / saved.relative_path
            raw_before_patch = note_file.read_text(encoding="utf-8")
            await runtime.notes.body_patcher.patch_note_body(
                path=saved.relative_path,
                expected_content_hash=hash_text(raw_before_patch),
                replacements=(("Updated paragraph.", "Patched paragraph."),),
            )
            assert mutation_notifications == 3

            raw_before_fm_repair = note_file.read_text(encoding="utf-8")
            await runtime.notes.repairer.repair_note_frontmatter(
                path=saved.relative_path,
                expected_content_hash=hash_text(raw_before_fm_repair),
                replacement_frontmatter={
                    "alexandria_type": "job_plan",
                    "id": saved.note_id,
                    "title": "Auto Embed Target",
                    "status": "active",
                    "project": "auto-embed-tests",
                },
            )
            assert mutation_notifications == 4

            raw_before_raw_repair = note_file.read_text(encoding="utf-8")
            repaired_raw = raw_before_raw_repair.replace(
                "Patched paragraph.", "Raw repaired paragraph."
            )
            await runtime.notes.repairer.repair_note_raw(
                path=saved.relative_path,
                expected_content_hash=hash_text(raw_before_raw_repair),
                raw_content=repaired_raw,
            )
            assert mutation_notifications == 5

            destination_path = "Alexandria/Moved/Auto Embed Target.md"
            move_report = await runtime.moves.apply(
                ObsidianVaultMoveApplyRequest(
                    moves=(
                        ObsidianVaultMoveRequest(
                            source_path=saved.relative_path,
                            destination_path=destination_path,
                            reason="verify move triggers auto embedding",
                        ),
                    ),
                    reindex=True,
                    report_path=None,
                    verification_query=None,
                )
            )
            assert move_report.status == "succeeded"
            assert mutation_notifications == 6
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)
