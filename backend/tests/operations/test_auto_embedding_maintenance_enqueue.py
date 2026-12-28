"""PostgreSQL auto-enqueue coalescing, follow-up scheduling, and note-mutation hooks."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import anyio
import pytest
from sqlalchemy import func, select
from tests.config_test_data import maintenance_queue_config_values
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
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    EmbeddingReindexJobResult,
    MaintenanceJobSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobStatus,
)
from app.operations.infrastructure.maintenance_models import MaintenanceJobORM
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


class _FailingAutoSubmitter(PostgresMaintenanceJobQueue):
    """Fail only the queue operation invoked by the mutation hook."""

    calls = 0

    async def enqueue_auto_embedding_reindex(self) -> MaintenanceJobSnapshot:
        self.calls += 1
        raise MaintenanceQueueUnavailableError("queue offline")


@pytest.mark.usefixtures("ahead_queue_clock")
def test_auto_embedding_enqueue_coalesces_bursts_and_queues_followups() -> None:
    """Auto-enqueue coalesces QUEUED bursts, queues follow-ups on RUNNING/SUCCEEDED, and wakes delayed."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        config = MaintenanceQueueConfig(
            _env_file=None,
            **maintenance_queue_config_values(batch_limit=120, submission_limit=1),
        )
        queue = PostgresMaintenanceJobQueue(database=database, config=config)
        duplicate_queue = PostgresMaintenanceJobQueue(database=database, config=config)
        worker_store = PostgresMaintenanceJobWorkerStore(
            database=database, config=config
        )
        try:
            burst = await asyncio.gather(
                *(queue.enqueue_auto_embedding_reindex() for _ in range(5))
            )
            assert len({item.job_id for item in burst}) == 1
            (first,) = (item for item in burst if not item.deduplicated)
            assert first.requested_by == "auto-note-mutation"
            assert first.limit == 120
            assert first.force is False
            assert first.status is MaintenanceJobStatus.QUEUED
            assert first.available_at - first.submitted_at == timedelta(
                milliseconds=250
            )

            for delay, ready in (
                (timedelta(minutes=1), False),
                (timedelta(seconds=-1), True),
            ):
                async with database.session_factory().begin() as session:
                    row = await session.get(MaintenanceJobORM, first.job_id)
                    assert row is not None
                    row.available_at = (
                        await session.scalar(select(func.clock_timestamp())) + delay
                    )
                duplicate = await duplicate_queue.enqueue_auto_embedding_reindex()
                assert duplicate.deduplicated
                assert duplicate_queue.wakeup_event.is_set() is ready
                if not ready:
                    assert await worker_store.claim_next("worker-auto") is None

            await asyncio.wait_for(queue.wakeup_event.wait(), timeout=3)

            claimed_first = await worker_store.claim_next("worker-auto")
            assert claimed_first is not None
            assert claimed_first.job.job_id == first.job_id

            # Mutation arriving while first job is RUNNING must queue one follow-up pass.
            queue.wakeup_event.clear()
            followup = await queue.enqueue_auto_embedding_reindex()
            assert followup.deduplicated is False
            assert followup.job_id != first.job_id
            assert followup.status is MaintenanceJobStatus.QUEUED

            # A second mutation while that follow-up is QUEUED coalesces into the follow-up.
            coalesced_followup = await queue.enqueue_auto_embedding_reindex()
            assert coalesced_followup.deduplicated is True
            assert coalesced_followup.job_id == followup.job_id

            assert await worker_store.complete_succeeded(
                job_id=first.job_id,
                attempt=claimed_first.attempt,
                lease_owner=claimed_first.lease_owner,
                result=EmbeddingReindexJobResult(scanned=2, updated=2, skipped=0),
            )
            await asyncio.wait_for(queue.wakeup_event.wait(), timeout=3)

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
            assert after_succeeded.deduplicated is False
            assert after_succeeded.job_id not in {first.job_id, followup.job_id}
            assert after_succeeded.status is MaintenanceJobStatus.QUEUED
            await asyncio.wait_for(queue.wakeup_event.wait(), timeout=3)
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

        database = Database(database_url=os.environ["DATABASE_URL"])
        session = database.session()
        mutation_notifications = 0

        async def record_mutation() -> None:
            nonlocal mutation_notifications
            mutation_notifications += 1

        try:
            failing = _FailingAutoSubmitter(
                database,
                MaintenanceQueueConfig(
                    _env_file=None, **maintenance_queue_config_values()
                ),
            )
            await create_auto_embedding_mutation_hook(
                EnabledMaintenanceQueue(queue=failing)
            )()
            assert failing.calls == 1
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
            unchanged_command = replace(
                write_command,
                note=replace(
                    write_command.note, expected_content_hash=updated.note.content_hash
                ),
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
