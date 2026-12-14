"""Projection source snapshots built from the rebuildable Obsidian index."""

from __future__ import annotations

import asyncio
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from sqlalchemy import func, select

from app.obsidian.application.graph.projection.obsidian_graph_projection_source_builder import (
    ObsidianGraphProjectionSourceBuilder,
)
from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjection,
    ObsidianGraphProjectionSourceMetrics,
    ObsidianGraphProjectionSourceSnapshot,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.domain.event_enum.obsidian_graph_enums import (
    ObsidianGraphProjectionIssueCode,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_source_repository import (
    IObsidianGraphProjectionSourceRepository,
    ObsidianGraphProjectionSourceEdge,
    ObsidianGraphProjectionSourceNote,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_projection_compute_provider import (
    create_native_obsidian_graph_projection_compute_provider,
)
from app.obsidian.infrastructure.graph.sqlalchemy_obsidian_graph_projection_source import (
    SqlAlchemyObsidianGraphProjectionSource,
)
from app.obsidian.infrastructure.models import (
    obsidian_index_models as _obsidian_index_models,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianEdgeORM,
    ObsidianFileORM,
)
from app.shared.infrastructure.database import Database

_OBSIDIAN_MODELS_LOADED = _obsidian_index_models
_NOW = datetime(2026, 8, 3, tzinfo=UTC)


class _EmptyProjectionSource(IObsidianGraphProjectionSourceRepository):
    async def list_projection_notes(
        self,
    ) -> tuple[ObsidianGraphProjectionSourceNote, ...]:
        return ()

    async def list_projection_edges(
        self,
    ) -> tuple[ObsidianGraphProjectionSourceEdge, ...]:
        return ()


def test_builder_runs_native_compute_off_loop_after_source_reads() -> None:
    """The async source remains on-loop while synchronous compute uses a worker."""
    snapshot = ObsidianGraphProjectionSourceSnapshot(
        projection=ObsidianGraphProjection(),
        metrics=ObsidianGraphProjectionSourceMetrics(
            scanned=0,
            indexed=0,
            skipped=0,
            errors=0,
        ),
    )

    class _ThreadObservingSource(_EmptyProjectionSource):
        def __init__(self) -> None:
            self.threads: list[int] = []

        async def list_projection_notes(
            self,
        ) -> tuple[ObsidianGraphProjectionSourceNote, ...]:
            self.threads.append(threading.get_ident())
            return ()

        async def list_projection_edges(
            self,
        ) -> tuple[ObsidianGraphProjectionSourceEdge, ...]:
            self.threads.append(threading.get_ident())
            return ()

    class _BlockingComputeProvider:
        def __init__(self) -> None:
            self.started = threading.Event()
            self.release = threading.Event()
            self.finished = threading.Event()
            self.thread_id: int | None = None

        def compute(
            self,
            notes: tuple[ObsidianGraphProjectionSourceNote, ...],
            edges: tuple[ObsidianGraphProjectionSourceEdge, ...],
            batch_size: int,
        ) -> ObsidianGraphProjectionSourceSnapshot:
            assert notes == ()
            assert edges == ()
            assert batch_size == 500
            self.thread_id = threading.get_ident()
            self.started.set()
            if self.thread_id == threading.main_thread().ident:
                raise AssertionError("graph compute ran on the event loop thread")
            if not self.release.wait(timeout=5):
                raise TimeoutError("test did not release graph compute")
            self.finished.set()
            return snapshot

    source = _ThreadObservingSource()
    compute_provider = _BlockingComputeProvider()
    builder = ObsidianGraphProjectionSourceBuilder(
        compute_provider=compute_provider,
        source=source,
    )

    async def scenario() -> tuple[
        ObsidianGraphProjectionSourceSnapshot,
        bool,
        int,
        tuple[int, ...],
        int,
    ]:
        event_loop_thread = threading.get_ident()
        build = asyncio.create_task(builder.build())
        responsive = asyncio.Event()

        async def mark_responsive() -> None:
            responsive.set()

        try:
            assert await anyio.to_thread.run_sync(compute_provider.started.wait, 5)
            marker = asyncio.create_task(mark_responsive())
            await responsive.wait()
            await marker
        finally:
            compute_provider.release.set()
        result = await build
        return (
            result,
            responsive.is_set(),
            event_loop_thread,
            tuple(source.threads),
            compute_provider.thread_id or -1,
        )

    result, responsive, event_loop_thread, source_threads, compute_thread = anyio.run(
        scenario
    )

    assert result == snapshot
    assert responsive is True
    assert source_threads == (event_loop_thread, event_loop_thread)
    assert compute_thread != event_loop_thread
    assert compute_provider.finished.is_set()


def _note(
    note_id: str,
    *,
    index_status: ObsidianIndexStatus = ObsidianIndexStatus.INDEXED,
    error_message: str | None = None,
) -> ObsidianFileORM:
    return ObsidianFileORM(
        note_id=note_id,
        relative_path=f"Alexandria/Contexts/{note_id}.md",
        alexandria_type="context",
        title=note_id,
        status="active",
        tags=[],
        project="heterarchy-alexandria",
        source="test",
        content_hash=f"hash-{note_id}",
        frontmatter_json={},
        body=f"# {note_id}",
        index_status=index_status.value,
        error_message=error_message,
        size_bytes=10,
        modified_at=_NOW,
        indexed_at=_NOW,
    )


def _edge(
    edge_id: str,
    *,
    source_note_id: str,
    target_note_id: str | None,
    target_path: str,
) -> ObsidianEdgeORM:
    return ObsidianEdgeORM(
        edge_id=edge_id,
        source_note_id=source_note_id,
        target_note_id=target_note_id,
        target_path=target_path,
        relation="related",
        confidence=0.8,
        source_kind="frontmatter",
        indexed_at=_NOW,
    )


def test_builder_returns_deterministic_typed_batches_from_postgresql_index(
    tmp_path: Path,
) -> None:
    """Only healthy indexed rows should appear in stable projection batches."""

    async def scenario():
        database = Database(
            database_url=os.environ["DATABASE_URL"],
            create_schema=True,
        )
        await database.initialize()
        session = database.session()
        try:
            session.add_all(
                [
                    _note("note-z"),
                    _note(
                        "note-error",
                        index_status=ObsidianIndexStatus.ERROR,
                        error_message="frontmatter validation failed",
                    ),
                    _note("note-a"),
                    _note("note-stale", index_status=ObsidianIndexStatus.STALE),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    _edge(
                        "edge-z",
                        source_note_id="note-z",
                        target_note_id="note-a",
                        target_path="old/path.md",
                    ),
                    _edge(
                        "edge-a",
                        source_note_id="note-a",
                        target_note_id=None,
                        target_path="Missing.md",
                    ),
                ]
            )
            await session.commit()
            before = (
                await session.scalar(select(func.count()).select_from(ObsidianFileORM)),
                await session.scalar(select(func.count()).select_from(ObsidianEdgeORM)),
            )
            builder = ObsidianGraphProjectionSourceBuilder(
                compute_provider=create_native_obsidian_graph_projection_compute_provider(),
                source=SqlAlchemyObsidianGraphProjectionSource(session=session),
                batch_size=1,
            )
            first = await builder.build()
            second = await builder.build()
            after = (
                await session.scalar(select(func.count()).select_from(ObsidianFileORM)),
                await session.scalar(select(func.count()).select_from(ObsidianEdgeORM)),
            )
            assert before == after
            return first, second, (int(after[0] or 0), int(after[1] or 0))
        finally:
            await session.close()
            await database.shutdown()

    first, second, row_counts = anyio.run(scenario)

    assert first == second
    assert row_counts == (4, 2)
    assert not (tmp_path / "vault").exists()
    assert tuple(node.note_id for node in first.projection.nodes) == (
        "note-a",
        "note-z",
    )
    assert tuple(edge.edge_id for edge in first.projection.edges) == ("edge-z",)
    assert first.projection.edges[0].target_note_id == "note-a"
    assert first.projection.edges[0].target_path == ("Alexandria/Contexts/note-a.md")
    assert len(first.issue_details) == 1
    assert first.issue_details[0].edge_id == "edge-a"
    assert first.issue_details[0].source_note_id == "note-a"
    assert first.issue_details[0].target_path == "Missing.md"
    assert tuple(issue.code for issue in first.issues) == (
        ObsidianGraphProjectionIssueCode.INDEX_ERROR,
        ObsidianGraphProjectionIssueCode.MISSING_TARGET_NOTE,
    )
    assert first.issues[0].note_id == "note-error"
    assert first.issues[1].note_id == "note-a"
    assert first.issues[1].relative_path == "Missing.md"
    assert first.issues[1].edge_id == "edge-a"
    assert first.metrics.scanned == 6
    assert first.metrics.indexed == 3
    assert first.metrics.skipped == 3
    assert first.metrics.errors == 2


def test_builder_resolves_unique_obsidian_filename_targets() -> None:
    """A unique filename match should resolve bare/source-relative wikilink paths."""

    async def scenario():
        class _Source(IObsidianGraphProjectionSourceRepository):
            async def list_projection_notes(
                self,
            ) -> tuple[ObsidianGraphProjectionSourceNote, ...]:
                return (
                    {
                        "note_id": "source",
                        "relative_path": "Alexandria/Contexts/source.md",
                        "alexandria_type": "context",
                        "title": "source",
                        "status": "active",
                        "project": "heterarchy-alexandria",
                        "aliases": [],
                        "index_status": "indexed",
                    },
                    {
                        "note_id": "target",
                        "relative_path": "Alexandria/Skills/Active/Target.md",
                        "alexandria_type": "context",
                        "title": "Target",
                        "status": "active",
                        "project": "heterarchy-alexandria",
                        "aliases": [],
                        "index_status": "indexed",
                    },
                )

            async def list_projection_edges(
                self,
            ) -> tuple[ObsidianGraphProjectionSourceEdge, ...]:
                return (
                    {
                        "edge_id": "edge-bare",
                        "source_note_id": "source",
                        "source_path": "Alexandria/Contexts/source.md",
                        "target_note_id": None,
                        "target_path": "Alexandria/Contexts/Target.md",
                        "relation": "related",
                        "confidence": 0.8,
                        "source_kind": "frontmatter",
                    },
                )

        return await ObsidianGraphProjectionSourceBuilder(
            compute_provider=create_native_obsidian_graph_projection_compute_provider(),
            source=_Source(),
        ).build()

    snapshot = anyio.run(scenario)

    assert snapshot.projection.edges[0].target_note_id == "target"
    assert snapshot.projection.edges[0].target_path == (
        "Alexandria/Skills/Active/Target.md"
    )
    assert snapshot.issues == ()


def test_builder_rejects_non_positive_batch_size() -> None:
    """A batch size must be positive before the source is queried."""
    with pytest.raises(ValueError, match="batch_size must be greater than zero"):
        ObsidianGraphProjectionSourceBuilder(
            compute_provider=create_native_obsidian_graph_projection_compute_provider(),
            source=_EmptyProjectionSource(),
            batch_size=0,
        )


def test_sqlalchemy_source_projects_lightweight_wire_ready_rows() -> None:
    """Projection source SQL streams wire-ready note and edge dicts without ORM hydration."""

    async def scenario() -> tuple[
        tuple[ObsidianGraphProjectionSourceNote, ...],
        tuple[ObsidianGraphProjectionSourceEdge, ...],
    ]:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
            create_schema=True,
        )
        await database.initialize()
        session = database.session()
        try:
            aliased = _note("note-aliased")
            aliased.frontmatter_json = {
                "aliases": [" Alias One ", "", "Alias Two"],
                "heavy_unused_key": "x" * 1024,
            }
            plain = _note("note-plain")
            plain.frontmatter_json = {"heavy_unused_key": "y" * 1024}
            session.add_all([aliased, plain])
            await session.flush()
            session.add_all(
                [
                    _edge(
                        "edge-aliased",
                        source_note_id="note-aliased",
                        target_note_id="note-plain",
                        target_path="Alexandria/Contexts/note-plain.md",
                    ),
                    _edge(
                        "edge-plain",
                        source_note_id="note-plain",
                        target_note_id=None,
                        target_path="Missing.md",
                    ),
                ]
            )
            await session.commit()
            source = SqlAlchemyObsidianGraphProjectionSource(session=session)
            notes = await source.list_projection_notes()
            edges = await source.list_projection_edges()
            return notes, edges
        finally:
            await session.close()
            await database.shutdown()

    notes, edges = anyio.run(scenario)

    by_id = {note["note_id"]: note for note in notes}
    assert by_id["note-aliased"]["aliases"] == ["Alias One", "Alias Two"]
    assert by_id["note-plain"]["aliases"] == []
    assert tuple(edge["edge_id"] for edge in edges) == ("edge-aliased", "edge-plain")
