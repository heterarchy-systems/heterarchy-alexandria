"""PostgreSQL/Rust graph projection rebuild/status operation contracts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import anyio
import pytest
from tests.obsidian.graph.fakes.fake_obsidian_graph_projection_repository import (
    FakeObsidianGraphProjectionRepository,
)

from app.obsidian.application.graph.projection import (
    obsidian_graph_projection_rebuild_service as projection_rebuild_module,
)
from app.obsidian.application.graph.projection.obsidian_graph_projection_rebuild_service import (
    ObsidianGraphProjectionOperationError,
    ObsidianGraphProjectionRebuildService,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjection,
    ObsidianGraphProjectionBatch,
    ObsidianGraphProjectionEdge,
    ObsidianGraphProjectionIssue,
    ObsidianGraphProjectionIssueCount,
    ObsidianGraphProjectionNode,
    ObsidianGraphProjectionSourceMetrics,
    ObsidianGraphProjectionSourceSnapshot,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianRelationType,
)
from app.obsidian.domain.event_enum.obsidian_graph_enums import (
    ObsidianGraphProjectionIssueCode,
)


class _StaticSourceBuilder:
    def __init__(self, snapshot: ObsidianGraphProjectionSourceSnapshot) -> None:
        self.calls = 0
        self._snapshot = snapshot

    async def build(self) -> ObsidianGraphProjectionSourceSnapshot:
        self.calls += 1
        return self._snapshot


class _RecordingProjectionRepository(FakeObsidianGraphProjectionRepository):
    def __init__(self, *, fail_batch_index: int | None = None) -> None:
        super().__init__()
        self.calls: list[tuple[str, str, object]] = []
        self._staged_batch_counts: dict[str, int] = {}
        self._fail_batch_index = fail_batch_index
        self.fail_abort = False

    async def start_rebuild(self, run_id: str, projection_version: int) -> None:
        self.calls.append(("start", run_id, projection_version))
        self._staged_batch_counts[run_id] = 0
        await super().start_rebuild(
            run_id=run_id,
            projection_version=projection_version,
        )

    async def write_rebuild_batch(
        self,
        run_id: str,
        projection_version: int,
        batch: ObsidianGraphProjection,
    ) -> None:
        batch_index = self._staged_batch_counts[run_id]
        self._staged_batch_counts[run_id] = batch_index + 1
        self.calls.append(("batch", run_id, batch))
        if self._fail_batch_index == batch_index:
            raise RuntimeError("graph adapter write failed")
        await super().write_rebuild_batch(
            run_id=run_id,
            projection_version=projection_version,
            batch=batch,
        )

    async def complete_rebuild(
        self,
        run_id: str,
        projection_version: int,
        issue_counts: tuple[ObsidianGraphProjectionIssueCount, ...] = (),
    ) -> None:
        self.calls.append(("complete", run_id, projection_version))
        await super().complete_rebuild(
            run_id=run_id,
            projection_version=projection_version,
            issue_counts=issue_counts,
        )
        self._staged_batch_counts.pop(run_id, None)

    async def abort_rebuild(self, run_id: str) -> None:
        self.calls.append(("abort", run_id, 0))
        if self.fail_abort:
            raise OSError("password=do-not-report abort cleanup failed")
        await super().abort_rebuild(run_id=run_id)
        self._staged_batch_counts.pop(run_id, None)


def _clock(values: tuple[float, ...]) -> Callable[[], float]:
    remaining = list(values)

    def now() -> float:
        return remaining.pop(0)

    return now


def _projection_snapshot() -> ObsidianGraphProjectionSourceSnapshot:
    node_a = ObsidianGraphProjectionNode(
        note_id="note-a",
        relative_path="Alexandria/Contexts/note-a.md",
        alexandria_type=AlexandriaNoteType.CONTEXT,
        title="A",
        status="active",
        project="heterarchy-alexandria",
    )
    node_b = ObsidianGraphProjectionNode(
        note_id="note-b",
        relative_path="Alexandria/Contexts/note-b.md",
        alexandria_type=AlexandriaNoteType.CONTEXT,
        title="B",
        status="active",
        project="heterarchy-alexandria",
    )
    edge = ObsidianGraphProjectionEdge(
        edge_id="edge-a-b",
        source_note_id="note-a",
        source_path="Alexandria/Contexts/note-a.md",
        target_note_id="note-b",
        target_path="Alexandria/Contexts/note-b.md",
        relation=ObsidianRelationType.RELATED,
        confidence=0.8,
        source_kind=ObsidianEdgeSourceKind.FRONTMATTER,
    )
    issue = ObsidianGraphProjectionIssue(
        code=ObsidianGraphProjectionIssueCode.MISSING_TARGET_NOTE,
        relative_path="Alexandria/Missing.md",
        edge_id="edge-missing",
        detail="target note is not in the healthy index",
    )
    return ObsidianGraphProjectionSourceSnapshot(
        projection=ObsidianGraphProjection(nodes=(node_a, node_b), edges=(edge,)),
        batches=(
            ObsidianGraphProjectionBatch(
                batch_index=0,
                projection=ObsidianGraphProjection(nodes=(node_a,), edges=(edge,)),
            ),
            ObsidianGraphProjectionBatch(
                batch_index=1,
                projection=ObsidianGraphProjection(nodes=(node_b,), edges=()),
            ),
        ),
        issues=(issue,),
        metrics=ObsidianGraphProjectionSourceMetrics(
            scanned=5,
            indexed=3,
            skipped=2,
            errors=1,
        ),
    )


def test_enabled_rebuild_uses_builder_snapshot_and_reports_counts(
    tmp_path: Path,
) -> None:
    """Enabled rebuild should read only the index snapshot and write the adapter."""
    snapshot = _projection_snapshot()
    builder = _StaticSourceBuilder(snapshot)
    repository = _RecordingProjectionRepository()

    async def scenario() -> tuple[object, object]:
        service = ObsidianGraphProjectionRebuildService(
            source_builder=builder,
            reader=repository,
            writer=repository,
            run_id_factory=lambda: "run-enabled",
            monotonic_seconds=_clock((10.0, 12.5)),
        )
        return await service.rebuild(include_issue_details=True), await service.status()

    report, status = anyio.run(scenario)

    assert builder.calls == 1
    assert [call[0] for call in repository.calls] == [
        "start",
        "batch",
        "batch",
        "complete",
    ]
    assert {call[1] for call in repository.calls} == {"run-enabled"}
    assert report.status == "completed"
    assert report.graph_read_model == "postgresql"
    assert report.run_id == "run-enabled"
    assert report.scanned == 5
    assert report.indexed == 3
    assert report.updated == 3
    assert report.skipped == 2
    assert report.errors == ()
    assert tuple(issue.code for issue in report.issues) == ("missing_target_note",)
    assert report.issue_total == 1
    assert [(item.code, item.count) for item in report.issue_counts] == [
        (ObsidianGraphProjectionIssueCode.MISSING_TARGET_NOTE, 1)
    ]
    assert report.issues_truncated is False
    assert report.duration_seconds == 2.5
    assert status.status == "ready"
    assert status.enabled is True
    assert status.node_count == 2
    assert status.edge_count == 1
    assert status.run_id == "run-enabled"
    assert status.projection_version == 1
    assert status.last_run_issue_total == 1
    assert [(item.code, item.count) for item in status.last_run_issue_counts] == [
        (ObsidianGraphProjectionIssueCode.MISSING_TARGET_NOTE, 1)
    ]
    assert not (tmp_path / "vault").exists()


def test_enabled_rebuild_surfaces_adapter_failure_without_markdown_mutation(
    tmp_path: Path,
) -> None:
    """Adapter failures should be reported as operation errors, not vault writes."""
    builder = _StaticSourceBuilder(_projection_snapshot())
    repository = _RecordingProjectionRepository(fail_batch_index=1)

    async def scenario() -> object:
        service = ObsidianGraphProjectionRebuildService(
            source_builder=builder,
            reader=repository,
            writer=repository,
            run_id_factory=lambda: "run-failed",
            monotonic_seconds=_clock((20.0, 21.0)),
        )
        before = await repository.state()
        report = await service.rebuild(include_issue_details=True)
        return report, before, await repository.state()

    report, before, after = anyio.run(scenario)

    assert report.status == "failed"
    assert report.updated == 0
    assert tuple(issue.code for issue in report.issues) == ("missing_target_note",)
    assert tuple(error.code for error in report.errors) == ("adapter_write_failed",)
    assert "RuntimeError" in (report.errors[-1].detail or "")
    assert before == after
    assert repository.calls[-1][0] == "abort"
    assert not (tmp_path / "vault").exists()


def test_rebuild_converts_only_the_requested_issue_detail_sample(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue counts stay exact while operation DTOs are built only for samples."""
    base = _projection_snapshot()
    issues = tuple(
        ObsidianGraphProjectionIssue(
            code=ObsidianGraphProjectionIssueCode.MISSING_TARGET_NOTE,
            relative_path=f"Alexandria/Missing-{index}.md",
            edge_id=f"edge-missing-{index}",
            detail="target note is not in the healthy index",
        )
        for index in range(5)
    )
    snapshot = replace(
        base,
        issues=issues,
        metrics=replace(base.metrics, errors=len(issues)),
    )
    converted: list[ObsidianGraphProjectionIssue] = []
    original_conversion = projection_rebuild_module._operation_issue

    def record_conversion(
        issue: ObsidianGraphProjectionIssue,
    ) -> ObsidianGraphProjectionOperationError:
        converted.append(issue)
        return original_conversion(issue)

    monkeypatch.setattr(
        projection_rebuild_module,
        "_operation_issue",
        record_conversion,
    )

    async def scenario() -> tuple[
        object,
        object,
        tuple[ObsidianGraphProjectionIssue, ...],
        tuple[ObsidianGraphProjectionIssue, ...],
    ]:
        repository = _RecordingProjectionRepository()
        service = ObsidianGraphProjectionRebuildService(
            source_builder=_StaticSourceBuilder(snapshot),
            reader=repository,
            writer=repository,
            run_id_factory=iter(("no-details", "sampled-details")).__next__,
        )
        no_details = await service.rebuild(include_issue_details=False)
        no_details_converted = tuple(converted)
        converted.clear()
        sampled = await service.rebuild(include_issue_details=True, issue_limit=2)
        sampled_converted = tuple(converted)
        return no_details, sampled, no_details_converted, sampled_converted

    no_details, sampled, no_details_converted, sampled_converted = anyio.run(scenario)

    assert no_details_converted == ()
    assert sampled_converted == issues[:2]
    assert no_details.issues == ()
    assert len(sampled.issues) == 2
    assert tuple(issue.edge_id for issue in sampled.issues) == (
        "edge-missing-0",
        "edge-missing-1",
    )
    for report in (no_details, sampled):
        assert report.issue_total == 5
        assert [(item.code, item.count) for item in report.issue_counts] == [
            (ObsidianGraphProjectionIssueCode.MISSING_TARGET_NOTE, 5)
        ]
        assert report.issues_truncated is True


def test_enabled_status_distinguishes_uninitialized_from_successful_empty() -> None:
    """Metadata, not item counts, distinguishes never-built from empty-ready."""
    repository = _RecordingProjectionRepository()

    async def scenario() -> tuple[object, object]:
        service = ObsidianGraphProjectionRebuildService(
            source_builder=_StaticSourceBuilder(
                ObsidianGraphProjectionSourceSnapshot(
                    projection=ObsidianGraphProjection(),
                    metrics=ObsidianGraphProjectionSourceMetrics(
                        scanned=0, indexed=0, skipped=0, errors=0
                    ),
                )
            ),
            reader=repository,
            writer=repository,
            run_id_factory=lambda: "run-empty",
        )
        before = await service.status()
        await service.rebuild()
        return before, await service.status()

    before, after = anyio.run(scenario)

    assert before.status == "uninitialized"
    assert before.run_id is None
    assert after.status == "ready"
    assert after.run_id == "run-empty"
    assert after.node_count == after.edge_count == 0


def test_source_failure_returns_redacted_typed_failed_report() -> None:
    """Source exceptions must not escape or reveal exception messages."""

    class _SecretFailingBuilder:
        async def build(self) -> ObsidianGraphProjectionSourceSnapshot:
            raise RuntimeError("password=do-not-report graphdb://secret")

    async def scenario() -> object:
        repository = _RecordingProjectionRepository()
        return await ObsidianGraphProjectionRebuildService(
            source_builder=_SecretFailingBuilder(),
            reader=repository,
            writer=repository,
            run_id_factory=lambda: "run-source-failed",
        ).rebuild()

    report = anyio.run(scenario)

    assert report.status == "failed"
    assert report.run_id == "run-source-failed"
    assert report.scanned == report.indexed == report.updated == report.skipped == 0
    assert tuple(error.code for error in report.errors) == ("source_build_failed",)
    assert "do-not-report" not in (report.errors[0].detail or "")


def test_adapter_failure_preserves_primary_error_and_reports_abort_failure() -> None:
    """Cleanup failure should add a redacted diagnostic without masking primary."""
    repository = _RecordingProjectionRepository(fail_batch_index=0)
    repository.fail_abort = True

    async def scenario() -> object:
        return await ObsidianGraphProjectionRebuildService(
            source_builder=_StaticSourceBuilder(_projection_snapshot()),
            reader=repository,
            writer=repository,
            run_id_factory=lambda: "run-dual-failure",
        ).rebuild()

    report = anyio.run(scenario)

    assert report.status == "failed"
    assert tuple(error.code for error in report.errors[-2:]) == (
        "adapter_write_failed",
        "adapter_abort_failed",
    )
    assert "RuntimeError" in (report.errors[-2].detail or "")
    assert "OSError" in (report.errors[-1].detail or "")
    assert "do-not-report" not in (report.errors[-1].detail or "")


def test_cancelled_public_rebuild_leaves_writer_staging_until_completion() -> None:
    """Cancellation propagates without implicitly aborting the staging run."""

    async def scenario() -> object:
        write_started = asyncio.Event()
        release_write = asyncio.Event()

        class _BlockedWriter(_RecordingProjectionRepository):
            async def write_rebuild_batch(
                self,
                run_id: str,
                projection_version: int,
                batch: ObsidianGraphProjection,
            ) -> None:
                await super().write_rebuild_batch(
                    run_id=run_id,
                    projection_version=projection_version,
                    batch=batch,
                )
                write_started.set()
                await release_write.wait()

        writer = _BlockedWriter()
        service = ObsidianGraphProjectionRebuildService(
            source_builder=_StaticSourceBuilder(_projection_snapshot()),
            reader=writer,
            writer=writer,
            run_id_factory=lambda: "run-cancelled",
        )
        rebuild = asyncio.create_task(service.rebuild())
        try:
            await asyncio.wait_for(write_started.wait(), timeout=5)
            rebuild.cancel()
            with pytest.raises(asyncio.CancelledError):
                await rebuild

            before_completion = await service.status()
            await writer.complete_rebuild("run-cancelled", 1)
            after_completion = await service.status()
            return before_completion, after_completion
        finally:
            release_write.set()
            if not rebuild.done():
                rebuild.cancel()
            await asyncio.gather(rebuild, return_exceptions=True)

    before, after = anyio.run(scenario)

    assert before.status == "uninitialized"
    assert after.status == "ready"
    assert after.run_id == "run-cancelled"
    assert after.node_count == 1
    assert after.edge_count == 1


def test_rebuild_defaults_to_counted_diagnostics_without_large_detail_payload() -> None:
    """Default rebuild responses should summarize source issues and omit details."""

    async def scenario() -> object:
        repository = _RecordingProjectionRepository()
        service = ObsidianGraphProjectionRebuildService(
            source_builder=_StaticSourceBuilder(_projection_snapshot()),
            reader=repository,
            writer=repository,
            run_id_factory=lambda: "run-summary",
        )
        return await service.rebuild()

    report = anyio.run(scenario)

    assert report.status == "completed"
    assert report.issue_total == 1
    assert report.issues == ()
    assert report.issues_truncated is True
    assert report.errors == ()
