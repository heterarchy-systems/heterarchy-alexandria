"""Focused maintenance dead-letter lifecycle regressions."""

from __future__ import annotations

from datetime import UTC, datetime

import anyio
import pytest

from app.obsidian.domain.entities.obsidian_mutation_outcome import (
    ObsidianMutationOutcome,
)
from app.obsidian.domain.event_enum.obsidian_mutation_enums import (
    ObsidianMutationOutcomeStatus,
)
from app.operations.application.dlq.contracts import (
    ArchiveReader,
    ArchiveWriter,
    NoteOutcomeReader,
    PayloadReader,
)
from app.operations.application.dlq.reconcile_verdict import classify_receipts
from app.operations.application.maintenance_dlq_service import (
    MaintenanceDeadLetterLifecycleService,
)
from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterNotRetryableError,
    MaintenanceDeadLetterReader,
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import (
    MaintenanceDeadLetterContext,
    MaintenanceDeadLetterEntry,
    MaintenanceDeadLetterInspection,
    MaintenanceDeadLetterReconcileItem,
    MaintenanceDeadLetterRetireResult,
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterOutcomeClass,
    MaintenanceDeadLetterRecommendedAction,
    MaintenanceDeadLetterRetirementClassification,
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.shared.types.extra_types import JSONValue


class _FakeQueue:
    def __init__(
        self,
        context: MaintenanceDeadLetterContext,
        *,
        fail_finalize_once: bool = False,
    ) -> None:
        self.context: MaintenanceDeadLetterContext | None = context
        self.retry_calls: list[tuple[str, str]] = []
        self.finalize_calls: list[tuple[str, str, str | None]] = []
        self.fail_finalize_once = fail_finalize_once

    async def get_dead_letter(
        self, _entry_id: str
    ) -> MaintenanceDeadLetterContext | None:
        return self.context

    async def retry_dead_letter(
        self, entry_id: str, reason: str
    ) -> MaintenanceJobSnapshot:
        self.retry_calls.append((entry_id, reason))
        assert self.context is not None
        job = self.context.original_job
        assert job is not None
        queued = MaintenanceJobSnapshot(
            job_id=job.job_id,
            kind=job.kind,
            status=MaintenanceJobStatus.QUEUED,
            requested_by=job.requested_by,
            source_id=job.source_id,
            limit=job.limit,
            force=job.force,
            attempts=0,
            submitted_at=job.submitted_at,
            stream_id="9-0",
        )
        self.context = MaintenanceDeadLetterContext(
            entry=self.context.entry.__class__(
                entry_id=self.context.entry.entry_id,
                job_id=self.context.entry.job_id,
                kind=self.context.entry.kind,
                attempts=self.context.entry.attempts,
                failed_at=self.context.entry.failed_at,
                error_summary=self.context.entry.error_summary,
                source_stream_id=self.context.entry.source_stream_id,
                lifecycle=f"RETRIED:{job.job_id}",
                attempt_history=self.context.entry.attempt_history,
            ),
            original_job=queued,
            source_request=self.context.source_request,
        )
        return queued

    async def reserve_dead_letter_retirement(
        self, entry_id: str
    ) -> MaintenanceDeadLetterContext:
        assert self.context is not None
        self.context = MaintenanceDeadLetterContext(
            entry=self.context.entry.__class__(
                entry_id=self.context.entry.entry_id,
                job_id=self.context.entry.job_id,
                kind=self.context.entry.kind,
                attempts=self.context.entry.attempts,
                failed_at=self.context.entry.failed_at,
                error_summary=self.context.entry.error_summary,
                source_stream_id=self.context.entry.source_stream_id,
                lifecycle="RETIRING",
                attempt_history=self.context.entry.attempt_history,
            ),
            original_job=self.context.original_job,
            source_request=self.context.source_request,
        )
        return self.context

    async def finalize_dead_letter_retirement(
        self, entry_id: str, source_stream_id: str, job_id: str | None = None
    ) -> bool:
        self.finalize_calls.append((entry_id, source_stream_id, job_id))
        if self.fail_finalize_once:
            self.fail_finalize_once = False
            raise MaintenanceQueueUnavailableError("simulated cleanup interruption")
        self.context = None
        return True


class _MemoryArchive:
    """Insert-if-absent archive store standing in for the persistence boundary."""

    def __init__(self) -> None:
        self.bodies: dict[str, dict[str, JSONValue]] = {}

    async def write(self, identity: str, body: dict[str, JSONValue]) -> bool:
        if identity in self.bodies:
            return False
        self.bodies[identity] = body
        return True

    async def read(self, identity: str) -> dict[str, JSONValue] | None:
        return self.bodies.get(identity)


async def _unused_payload_reader(_source_id: str) -> dict[str, JSONValue] | None:
    raise AssertionError("staged payload must not be read for this scenario")


async def _unused_outcome_reader(_key: str) -> ObsidianMutationOutcome:
    raise AssertionError("note receipt must not be read for this scenario")


def _service(
    queue: _FakeQueue,
    *,
    reader: MaintenanceDeadLetterReader | None = None,
    payload_reader: PayloadReader = _unused_payload_reader,
    note_outcome_reader: NoteOutcomeReader = _unused_outcome_reader,
    archive_writer: ArchiveWriter | None = None,
    archive_reader: ArchiveReader | None = None,
) -> MaintenanceDeadLetterLifecycleService:
    archive = _MemoryArchive()
    return MaintenanceDeadLetterLifecycleService(
        reader=reader or queue,
        writer=queue,
        archive_namespace="dead",
        payload_reader=payload_reader,
        archive_writer=archive_writer or archive.write,
        archive_reader=archive_reader or archive.read,
        note_outcome_reader=note_outcome_reader,
    )


def _context(
    kind: MaintenanceJobKind = MaintenanceJobKind.EMBEDDING_REINDEX,
    *,
    payload_source: str = "source-1",
) -> MaintenanceDeadLetterContext:
    now = datetime(2026, 9, 30, tzinfo=UTC)
    entry = MaintenanceDeadLetterEntry(
        entry_id="7-0",
        job_id="job-1",
        kind=kind,
        attempts=3,
        failed_at=now,
        error_summary="terminal failure",
        source_stream_id="3-0",
    )
    request = MaintenanceJobRequest(
        kind=kind,
        requested_by="operator",
        source_id=payload_source,
        limit=50,
        force=False,
    )
    job = MaintenanceJobSnapshot(
        job_id="job-1",
        kind=kind,
        status=MaintenanceJobStatus.FAILED,
        requested_by=request.requested_by,
        source_id=request.source_id,
        limit=request.limit,
        force=request.force,
        attempts=entry.attempts,
        submitted_at=now,
        finished_at=now,
        stream_id=entry.source_stream_id,
        error_summary=entry.error_summary,
    )
    return MaintenanceDeadLetterContext(
        entry=entry,
        original_job=job,
        source_request=request,
    )


def test_definitive_embedding_failure_supports_dry_run_and_same_id_retry() -> None:
    async def scenario() -> tuple[bool, MaintenanceJobSnapshot, list[tuple[str, str]]]:
        queue = _FakeQueue(_context())
        service = _service(queue)
        preview = await service.retry("7-0", dry_run=True, reason="operator review")
        result = await service.retry("7-0", dry_run=False, reason="operator review")
        assert result.snapshot is not None
        return preview.dry_run, result.snapshot, queue.retry_calls

    dry_run, snapshot, calls = anyio.run(scenario)
    assert dry_run is True
    assert snapshot.job_id == "job-1"
    assert snapshot.status is MaintenanceJobStatus.QUEUED
    assert calls == [("7-0", "operator review")]


def test_unknown_batch_outcome_blocks_blind_retry() -> None:
    async def scenario() -> None:
        queue = _FakeQueue(
            _context(MaintenanceJobKind.BATCH_NOTE_WRITE, payload_source="batch-1")
        )

        async def payload_reader(_source_id: str) -> dict[str, JSONValue]:
            return {
                "operations": [
                    {
                        "op": "upsert",
                        "title": "A",
                        "body": "# A",
                        "relative_path": "Alexandria/A.md",
                    }
                ]
            }

        async def unknown(_key: str) -> ObsidianMutationOutcome:
            return ObsidianMutationOutcome(
                operation="note_write",
                idempotency_key="unknown",
                status=ObsidianMutationOutcomeStatus.UNKNOWN,
                evidence=("readback_failed",),
            )

        service = _service(
            queue,
            payload_reader=payload_reader,
            note_outcome_reader=unknown,
        )
        with pytest.raises(MaintenanceDeadLetterNotRetryableError):
            await service.retry("7-0", dry_run=False, reason="retry")
        reconciled = await service.reconcile("7-0")
        assert reconciled.outcome_class.value == "UNKNOWN_OUTCOME"
        assert queue.retry_calls == []

    anyio.run(scenario)


def test_reconcile_preserves_already_committed_batch_item() -> None:
    async def scenario() -> tuple[str, bool, str]:
        queue = _FakeQueue(
            _context(MaintenanceJobKind.BATCH_NOTE_WRITE, payload_source="batch-1")
        )

        async def payload_reader(_source_id: str) -> dict[str, JSONValue]:
            return {
                "operations": [
                    {
                        "op": "upsert",
                        "title": "A",
                        "body": "# A",
                        "relative_path": "Alexandria/A.md",
                    }
                ]
            }

        async def committed(key: str) -> ObsidianMutationOutcome:
            return ObsidianMutationOutcome(
                operation="note_write",
                idempotency_key=key,
                status=ObsidianMutationOutcomeStatus.COMMITTED,
                evidence=("durable_checkpoint_readback_verified",),
            )

        service = _service(
            queue,
            payload_reader=payload_reader,
            note_outcome_reader=committed,
        )
        result = await service.reconcile("7-0")
        return result.outcome_class.value, result.retryable, result.items[0].status

    outcome, retryable, item_status = anyio.run(scenario)
    assert outcome == "OBSOLETE"
    assert retryable is False
    assert item_status == "COMMITTED"


@pytest.mark.parametrize(
    ("statuses", "outcome_class", "retryable", "action"),
    [
        (
            ("COMMITTED", "NOT_COMMITTED"),
            MaintenanceDeadLetterOutcomeClass.DEFINITIVE_FAILURE,
            True,
            MaintenanceDeadLetterRecommendedAction.RETRY_SAME_IDENTITY,
        ),
        (
            ("NOT_COMMITTED", "CONFLICTED"),
            MaintenanceDeadLetterOutcomeClass.CONFLICT,
            False,
            MaintenanceDeadLetterRecommendedAction.RETIRE_CONFLICTED_ITEMS,
        ),
        (
            ("CONFLICTED", "RECONCILIATION_REQUIRED"),
            MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME,
            False,
            MaintenanceDeadLetterRecommendedAction.RECONCILE_UNKNOWN_ITEMS,
        ),
        (
            ("COMMITTED", "NON_RETRYABLE"),
            MaintenanceDeadLetterOutcomeClass.UNKNOWN_OUTCOME,
            False,
            MaintenanceDeadLetterRecommendedAction.RECONCILE_UNKNOWN_ITEMS,
        ),
    ],
)
def test_receipt_classification_ranks_unknown_then_conflict_then_pending(
    statuses: tuple[str, ...],
    outcome_class: MaintenanceDeadLetterOutcomeClass,
    retryable: bool,
    action: MaintenanceDeadLetterRecommendedAction,
) -> None:
    items = tuple(
        MaintenanceDeadLetterReconcileItem(
            index=index,
            idempotency_key=f"key-{index}",
            effect_identity=f"effect-{index}",
            status=status,
            evidence=(),
        )
        for index, status in enumerate(statuses)
    )
    verdict = classify_receipts(items)
    assert verdict.outcome_class is outcome_class
    assert verdict.retryable is retryable
    assert verdict.recommended_action == action


def test_retire_archives_provenance_before_exact_cleanup_and_inspect_reads_archive() -> (
    None
):
    async def scenario() -> tuple[bool, str, MaintenanceDeadLetterInspection]:
        queue = _FakeQueue(_context())
        service = _service(queue)
        result = await service.retire(
            "7-0",
            reason="already reviewed",
            classification=MaintenanceDeadLetterRetirementClassification.NON_RETRYABLE,
            retired_by="operator",
        )
        inspected = await service.inspect("7-0")
        return result.retired, result.archive_id, inspected

    retired, archive_id, inspected = anyio.run(scenario)
    assert retired is True
    assert archive_id == inspected.archive_id
    assert inspected.retired is True
    assert inspected.retirement_reason == "already reviewed"


def test_archive_violating_its_schema_fails_closed_instead_of_defaulting() -> None:
    async def scenario() -> None:
        queue = _FakeQueue(_context())
        archive = _MemoryArchive()
        service = _service(
            queue, archive_writer=archive.write, archive_reader=archive.read
        )
        await service.retire(
            "7-0",
            reason="already reviewed",
            classification=MaintenanceDeadLetterRetirementClassification.NON_RETRYABLE,
            retired_by="operator",
        )
        body = next(iter(archive.bodies.values()))
        del body["retired_at"]

        with pytest.raises(MaintenanceQueueUnavailableError):
            await service.inspect("7-0")

    anyio.run(scenario)


def test_concurrent_retirement_reports_first_persisted_archive_winner() -> None:
    async def scenario() -> tuple[
        list[MaintenanceDeadLetterRetireResult],
        dict[str, dict[str, JSONValue]],
        list[bool],
        list[dict[str, JSONValue] | None],
        list[tuple[str, str, str | None]],
    ]:
        queue = _FakeQueue(_context())
        archives: dict[str, dict[str, JSONValue]] = {}
        writer_started = anyio.Event()
        allow_archive_commit = anyio.Event()
        writer_results: list[bool] = []
        archive_reads: list[dict[str, JSONValue] | None] = []
        writer_calls = 0

        async def write_archive(identity: str, body: dict[str, JSONValue]) -> bool:
            nonlocal writer_calls
            writer_calls += 1
            if writer_calls == 2:
                writer_started.set()
            await allow_archive_commit.wait()
            if identity in archives:
                writer_results.append(False)
                return False
            archives[identity] = body
            writer_results.append(True)
            return True

        async def read_archive(identity: str) -> dict[str, JSONValue] | None:
            archive = archives.get(identity)
            archive_reads.append(archive)
            return archive

        service = _service(
            queue,
            archive_writer=write_archive,
            archive_reader=read_archive,
        )
        results: list[MaintenanceDeadLetterRetireResult] = []

        async def retire(
            reason: str,
            classification: MaintenanceDeadLetterRetirementClassification,
            retired_by: str,
        ) -> None:
            result = await service.retire(
                "7-0",
                reason=reason,
                classification=classification,
                retired_by=retired_by,
            )
            results.append(result)

        async with anyio.create_task_group() as task_group:
            task_group.start_soon(
                retire,
                "first request reason",
                MaintenanceDeadLetterRetirementClassification.NON_RETRYABLE,
                "first actor",
            )
            task_group.start_soon(
                retire,
                "second request reason",
                MaintenanceDeadLetterRetirementClassification.HISTORICAL_RESIDUAL,
                "second actor",
            )
            await writer_started.wait()
            assert archive_reads == [None, None]
            assert len(queue.finalize_calls) == 0
            allow_archive_commit.set()

        return results, archives, writer_results, archive_reads, queue.finalize_calls

    results, archives, writer_results, archive_reads, finalize_calls = anyio.run(
        scenario
    )
    assert len(results) == 2
    assert sorted(writer_results) == [False, True]
    assert archive_reads[:2] == [None, None]
    assert len(finalize_calls) == 2
    persisted = next(iter(archives.values()))
    assert len(archives) == 1
    retired_at = persisted["retired_at"]
    assert isinstance(retired_at, str)
    for result in results:
        assert result.retired is True
        assert result.pending_cleanup is False
        assert result.entry_id == persisted["entry_id"]
        assert result.job_id == persisted["job_id"]
        assert result.retired_by == persisted["retired_by"]
        assert result.reason == persisted["retirement_reason"]
        assert result.classification.value == persisted["retirement_classification"]
        assert result.retired_at == datetime.fromisoformat(retired_at)


def test_pending_cleanup_resume_reports_the_persisted_archive_metadata() -> None:
    async def scenario() -> tuple[
        MaintenanceDeadLetterRetireResult,
        MaintenanceDeadLetterRetireResult,
        dict[str, JSONValue],
        list[tuple[str, str, str | None]],
    ]:
        queue = _FakeQueue(_context(), fail_finalize_once=True)
        archive_store = _MemoryArchive()
        archives = archive_store.bodies
        service = _service(
            queue,
            archive_writer=archive_store.write,
            archive_reader=archive_store.read,
        )
        first = await service.retire(
            "7-0",
            reason="initial archive reason",
            classification=MaintenanceDeadLetterRetirementClassification.NON_RETRYABLE,
            retired_by="initial operator",
        )
        resumed = await service.retire(
            "7-0",
            reason="resume request reason",
            classification=MaintenanceDeadLetterRetirementClassification.HISTORICAL_RESIDUAL,
            retired_by="resume operator",
        )
        assert queue.context is None
        assert first.archive_id == resumed.archive_id
        return first, resumed, archives[first.archive_id], queue.finalize_calls

    first, resumed, archive, finalize_calls = anyio.run(scenario)
    assert first.retired is False
    assert first.pending_cleanup is True
    assert resumed.retired is True
    assert resumed.pending_cleanup is False
    assert first.entry_id == archive["entry_id"]
    assert first.job_id == archive["job_id"]
    assert first.retired_by == archive["retired_by"]
    assert first.reason == archive["retirement_reason"]
    assert first.classification.value == archive["retirement_classification"]
    assert resumed.archive_id == first.archive_id
    assert resumed.entry_id == archive["entry_id"]
    assert resumed.job_id == archive["job_id"]
    assert resumed.retired_by == archive["retired_by"]
    assert resumed.reason == archive["retirement_reason"]
    assert resumed.classification.value == archive["retirement_classification"]
    retired_at = archive["retired_at"]
    assert isinstance(retired_at, str)
    assert first.retired_at == datetime.fromisoformat(retired_at)
    assert resumed.retired_at == datetime.fromisoformat(retired_at)
    assert len(finalize_calls) == 2


@pytest.mark.parametrize("reader_mode", ["missing", "unreadable"])
def test_archive_conflict_without_readable_winner_keeps_retirement_reserved(
    reader_mode: str,
) -> None:
    async def scenario() -> tuple[str | None, list[tuple[str, str, str | None]]]:
        queue = _FakeQueue(_context())
        read_calls = 0

        async def write_archive(_identity: str, _body: dict[str, JSONValue]) -> bool:
            return False

        async def read_archive(_identity: str) -> dict[str, JSONValue] | None:
            nonlocal read_calls
            read_calls += 1
            if reader_mode == "unreadable" and read_calls > 1:
                raise OSError("archive winner could not be read")
            return None

        service = _service(
            queue,
            archive_writer=write_archive,
            archive_reader=read_archive,
        )
        with pytest.raises(MaintenanceQueueUnavailableError):
            await service.retire(
                "7-0",
                reason="archive conflict",
                classification=MaintenanceDeadLetterRetirementClassification.NON_RETRYABLE,
                retired_by="operator",
            )
        lifecycle = None if queue.context is None else queue.context.entry.lifecycle
        return lifecycle, queue.finalize_calls

    lifecycle, finalize_calls = anyio.run(scenario)
    assert lifecycle == "RETIRING"
    assert finalize_calls == []


def test_redis_unavailable_is_not_treated_as_an_alternate_authority() -> None:
    class UnavailableQueue:
        async def get_dead_letter(self, _entry_id: str) -> None:
            raise MaintenanceQueueUnavailableError("redis down")

    async def scenario() -> None:
        service = _service(_FakeQueue(_context()), reader=UnavailableQueue())
        with pytest.raises(MaintenanceQueueUnavailableError):
            await service.inspect("7-0")

    anyio.run(scenario)
