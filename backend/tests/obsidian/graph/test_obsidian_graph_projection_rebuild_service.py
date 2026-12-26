"""PostgreSQL/Rust graph projection rebuild/status operation contracts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import anyio
import pytest
from tests.in_process_index_lock import create_test_index_maintenance_coordinator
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
from app.obsidian.domain.contracts.obsidian_graph_issue_contracts import (
    ObsidianGraphIssueDetail,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjection,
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
    def __init__(self, *, fail_publish: bool = False) -> None:
        super().__init__()
        self.calls: list[tuple[str, str, object]] = []
        self._fail_publish = fail_publish

    async def publish_rebuild(
        self,
        *,
        run_id: str,
        projection_version: int,
        projection: ObsidianGraphProjection,
        issue_counts: tuple[ObsidianGraphProjectionIssueCount, ...] = (),
        issue_details: tuple[ObsidianGraphIssueDetail, ...] = (),
    ) -> None:
        self.calls.append(("publish", run_id, projection_version))
        if self._fail_publish:
            raise RuntimeError("graph adapter write failed")
        await super().publish_rebuild(
            run_id=run_id,
            projection_version=projection_version,
            projection=projection,
            issue_counts=issue_counts,
            issue_details=issue_details,
        )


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
        note_id=None,
    )
    issue_detail = ObsidianGraphIssueDetail(
        issue_id="a" * 64,
        code="missing_target_note",
        edge_id="edge-missing",
        source_note_id="note-a",
        source_path="Alexandria/Contexts/note-a.md",
        source_title="A",
        target_path="Alexandria/Missing.md",
        relation="related",
        detail="target note is not in the healthy index",
        projection_run_id=None,
    )
    return ObsidianGraphProjectionSourceSnapshot(
        projection=ObsidianGraphProjection(nodes=(node_a, node_b), edges=(edge,)),
        issues=(issue,),
        issue_details=(issue_detail,),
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
    """Enabled rebuild should read only the index snapshot and publish atomically."""
    snapshot = _projection_snapshot()
    builder = _StaticSourceBuilder(snapshot)
    repository = _RecordingProjectionRepository()

    async def scenario() -> tuple[
        object,
        object,
        tuple[str | None, tuple[ObsidianGraphIssueDetail, ...]],
    ]:
        service = ObsidianGraphProjectionRebuildService(
            source_builder=builder,
            reader=repository,
            writer=repository,
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
            run_id_factory=lambda: "run-enabled",
            monotonic_seconds=_clock((10.0, 12.5)),
        )
        return (
            await service.rebuild(include_issue_details=True),
            await service.status(),
            await repository.issue_details(),
        )

    report, status, cached_issues = anyio.run(scenario)

    assert builder.calls == 1
    assert repository.calls == [("publish", "run-enabled", 1)]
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
    assert cached_issues[0] == "run-enabled"
    assert len(cached_issues[1]) == 1
    assert cached_issues[1][0].projection_run_id == "run-enabled"
    assert not (tmp_path / "vault").exists()


def test_enabled_rebuild_surfaces_adapter_failure_without_markdown_mutation(
    tmp_path: Path,
) -> None:
    """Adapter failures should be reported as operation errors without state mutation."""
    builder = _StaticSourceBuilder(_projection_snapshot())
    repository = _RecordingProjectionRepository(fail_publish=True)

    async def scenario() -> object:
        service = ObsidianGraphProjectionRebuildService(
            source_builder=builder,
            reader=repository,
            writer=repository,
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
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
    assert repository.calls == [("publish", "run-failed", 1)]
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
            note_id=None,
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
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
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
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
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
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
            run_id_factory=lambda: "run-source-failed",
        ).rebuild()

    report = anyio.run(scenario)

    assert report.status == "failed"
    assert report.run_id == "run-source-failed"
    assert report.scanned == report.indexed == report.updated == report.skipped == 0
    assert tuple(error.code for error in report.errors) == ("source_build_failed",)
    assert "do-not-report" not in (report.errors[0].detail or "")


def test_cancelled_public_rebuild_does_not_publish_partial_projection() -> None:
    """Cancellation before atomic publish leaves the active projection untouched."""

    async def scenario() -> object:
        publish_started = asyncio.Event()
        release_publish = asyncio.Event()

        class _BlockedWriter(_RecordingProjectionRepository):
            async def publish_rebuild(
                self,
                *,
                run_id: str,
                projection_version: int,
                projection: ObsidianGraphProjection,
                issue_counts: tuple[ObsidianGraphProjectionIssueCount, ...] = (),
                issue_details: tuple[ObsidianGraphIssueDetail, ...] = (),
            ) -> None:
                publish_started.set()
                await release_publish.wait()
                await super().publish_rebuild(
                    run_id=run_id,
                    projection_version=projection_version,
                    projection=projection,
                    issue_counts=issue_counts,
                    issue_details=issue_details,
                )

        writer = _BlockedWriter()
        service = ObsidianGraphProjectionRebuildService(
            source_builder=_StaticSourceBuilder(_projection_snapshot()),
            reader=writer,
            writer=writer,
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
            run_id_factory=lambda: "run-cancelled",
        )
        rebuild = asyncio.create_task(service.rebuild())
        try:
            await asyncio.wait_for(publish_started.wait(), timeout=5)
            rebuild.cancel()
            with pytest.raises(asyncio.CancelledError):
                await rebuild
            return await service.status()
        finally:
            release_publish.set()
            if not rebuild.done():
                rebuild.cancel()
            await asyncio.gather(rebuild, return_exceptions=True)

    status = anyio.run(scenario)

    assert status.status == "uninitialized"


def test_rebuild_defaults_to_counted_diagnostics_without_large_detail_payload() -> None:
    """Default rebuild responses should summarize source issues and omit details."""

    async def scenario() -> object:
        repository = _RecordingProjectionRepository()
        service = ObsidianGraphProjectionRebuildService(
            source_builder=_StaticSourceBuilder(_projection_snapshot()),
            reader=repository,
            writer=repository,
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
            run_id_factory=lambda: "run-summary",
        )
        return await service.rebuild()

    report = anyio.run(scenario)

    assert report.status == "completed"
    assert report.issue_total == 1
    assert report.issues == ()
    assert report.issues_truncated is True
    assert report.errors == ()
