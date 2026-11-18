"""PostgreSQL/Rust graph projection repository regression tests."""

import asyncio
import os
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

import anyio
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.contracts.obsidian_graph_projection_contracts import (
    ObsidianGraphProjection,
    ObsidianGraphProjectionEdge,
    ObsidianGraphProjectionNode,
    ObsidianGraphProjectionState,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianRelationType,
)
from app.obsidian.domain.event_enum.obsidian_graph_enums import (
    ObsidianGraphContextSignalType,
    ObsidianGraphDirection,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_compute_provider import (
    IObsidianGraphProjectionComputeProvider,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_repository import (
    ObsidianGraphProjectionRepositories,
)
from app.obsidian.infrastructure.graph import (
    native_obsidian_graph_projection_reads as graph_reads_module,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_projection_compute_provider import (
    create_native_obsidian_graph_projection_compute_provider,
)
from app.obsidian.infrastructure.graph.native_obsidian_graph_projection_reads import (
    NativeGraphReadModule,
)
from app.obsidian.infrastructure.graph.postgresql_obsidian_graph_projection_repository import (
    create_postgresql_obsidian_graph_projection_repositories,
)
from app.shared.infrastructure.database import Database
from app.shared.infrastructure.native_compute.native_compute_extension import (
    load_native_compute_module,
)


def _projection() -> ObsidianGraphProjection:
    return ObsidianGraphProjection(
        nodes=(
            ObsidianGraphProjectionNode(
                note_id="a",
                relative_path="Contexts/A.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="A",
                status="active",
                project=None,
            ),
            ObsidianGraphProjectionNode(
                note_id="b",
                relative_path="Memory/B.md",
                alexandria_type=AlexandriaNoteType.MEMORY_COMPACT,
                title="B",
                status="active",
                project=None,
            ),
            ObsidianGraphProjectionNode(
                note_id="c",
                relative_path="Contexts/C.md",
                alexandria_type=AlexandriaNoteType.CONTEXT,
                title="C",
                status="active",
                project=None,
            ),
        ),
        edges=(
            ObsidianGraphProjectionEdge(
                edge_id="e-01",
                source_note_id="a",
                source_path="Contexts/A.md",
                target_note_id="b",
                target_path="Memory/B.md",
                relation=ObsidianRelationType.DERIVED_FROM,
                confidence=0.2,
                source_kind=ObsidianEdgeSourceKind.FRONTMATTER,
            ),
            ObsidianGraphProjectionEdge(
                edge_id="e-02",
                source_note_id="a",
                source_path="Contexts/A.md",
                target_note_id="b",
                target_path="Memory/B.md",
                relation=ObsidianRelationType.RELATED,
                confidence=0.9,
                source_kind=ObsidianEdgeSourceKind.WIKILINK,
            ),
            ObsidianGraphProjectionEdge(
                edge_id="e-03",
                source_note_id="c",
                source_path="Contexts/C.md",
                target_note_id="a",
                target_path="Contexts/A.md",
                relation=ObsidianRelationType.SUPPORTS,
                confidence=0.9,
                source_kind=ObsidianEdgeSourceKind.FRONTMATTER,
            ),
        ),
    )


def _repositories() -> ObsidianGraphProjectionRepositories:
    return create_postgresql_obsidian_graph_projection_repositories(
        database=cast(Database, object()),
        compute_provider=cast(IObsidianGraphProjectionComputeProvider, object()),
    )


def _postgres_repositories() -> tuple[Database, ObsidianGraphProjectionRepositories]:
    compute_provider = create_native_obsidian_graph_projection_compute_provider()
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    repositories = create_postgresql_obsidian_graph_projection_repositories(
        database=database,
        compute_provider=compute_provider,
    )
    return database, repositories


def test_rebuild_activates_stable_projection_state() -> None:
    async def scenario() -> None:
        repositories = _repositories()
        projection = _projection()

        await repositories.writer.start_rebuild("run-1", 1)
        await repositories.writer.write_rebuild_batch("run-1", 1, projection)
        await repositories.writer.complete_rebuild("run-1", 1)

        state = await repositories.reader.state()
        assert state.initialized is True
        assert state.run_id == "run-1"
        assert state.projection_version == 1
        assert tuple(node.note_id for node in state.projection.nodes) == (
            "a",
            "b",
            "c",
        )
        assert tuple(edge.edge_id for edge in state.projection.edges) == (
            "e-01",
            "e-02",
            "e-03",
        )

    anyio.run(scenario)


def test_related_notes_preserve_weighting_direction_and_best_edge() -> None:
    async def scenario() -> None:
        repositories = _repositories()
        await repositories.writer.start_rebuild("run-1", 1)
        await repositories.writer.write_rebuild_batch("run-1", 1, _projection())
        await repositories.writer.complete_rebuild("run-1", 1)

        related = await repositories.reader.related_notes("a", 10)

        assert tuple(item.note_id for item in related) == ("c", "b")
        assert related[0].direction is ObsidianGraphDirection.INCOMING
        assert related[0].score == pytest.approx(1.6)
        assert related[1].edge_id == "e-02"
        assert related[1].direction is ObsidianGraphDirection.OUTGOING
        assert related[1].score == pytest.approx(1.5)

    anyio.run(scenario)


def test_context_evidence_preserves_signal_mapping_and_edge_order() -> None:
    async def scenario() -> None:
        repositories = _repositories()
        await repositories.writer.start_rebuild("run-1", 1)
        await repositories.writer.write_rebuild_batch("run-1", 1, _projection())
        await repositories.writer.complete_rebuild("run-1", 1)

        evidence = await repositories.reader.context_evidence(("a", "b"))

        assert tuple(item.edge_id for item in evidence) == ("e-01", "e-02")
        assert evidence[0].signal is ObsidianGraphContextSignalType.LINEAGE
        assert evidence[1].signal is ObsidianGraphContextSignalType.RESUME_PATH
        assert evidence[1].target_title == "B"

    anyio.run(scenario)


@pytest.mark.parametrize("cancel_cold_load", (False, True))
def test_cold_load_is_singleflight_and_cannot_overwrite_rebuild_or_leak_session(
    monkeypatch: pytest.MonkeyPatch,
    cancel_cold_load: bool,
) -> None:
    """A real PG session gates cold load while publication or cancellation wins."""

    async def scenario() -> None:
        database, repositories = _postgres_repositories()
        release_session = asyncio.Event()
        first_load: asyncio.Task[ObsidianGraphProjectionState] | None = None
        second_load: asyncio.Task[ObsidianGraphProjectionState] | None = None
        try:
            await database.initialize()
            real_session_factory = database.session_factory()
            session_entered = asyncio.Event()
            session_open_count = 0
            session_close_count = 0

            @asynccontextmanager
            async def controlled_session() -> AsyncIterator[AsyncSession]:
                nonlocal session_open_count, session_close_count
                try:
                    async with real_session_factory() as session:
                        session_open_count += 1
                        session_entered.set()
                        await release_session.wait()
                        yield session
                finally:
                    session_close_count += 1

            monkeypatch.setattr(database, "session_factory", lambda: controlled_session)
            first_load = asyncio.create_task(repositories.reader.state())
            await asyncio.wait_for(session_entered.wait(), timeout=5)
            if cancel_cold_load:
                first_load.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first_load
                assert session_open_count == 1
                assert session_close_count == 1

                release_session.set()
                recovered = await repositories.reader.state()
                assert recovered.run_id == "postgresql-current"
                assert session_open_count == 2
                assert session_close_count == 2
                return

            second_dispatched = asyncio.Event()
            second_load = asyncio.create_task(repositories.reader.state())
            asyncio.get_running_loop().call_soon(second_dispatched.set)
            await asyncio.wait_for(second_dispatched.wait(), timeout=5)

            await repositories.writer.start_rebuild("fresh-run", 1)
            await repositories.writer.write_rebuild_batch("fresh-run", 1, _projection())
            await repositories.writer.complete_rebuild("fresh-run", 1)
            release_session.set()

            first, second = await asyncio.gather(first_load, second_load)
            active = await repositories.reader.state()
            assert first.run_id == "fresh-run"
            assert second.run_id == "fresh-run"
            assert active.run_id == "fresh-run"
            assert tuple(node.note_id for node in active.projection.nodes) == (
                "a",
                "b",
                "c",
            )
            assert session_open_count == 1
            assert session_close_count == 1
        finally:
            release_session.set()
            owned_tasks = tuple(
                task for task in (first_load, second_load) if task is not None
            )
            await asyncio.gather(*owned_tasks, return_exceptions=True)
            await database.shutdown()

    anyio.run(scenario)


@pytest.mark.parametrize("read_kind", ("related_notes", "context_evidence"))
@pytest.mark.parametrize("cancel_caller", (False, True))
def test_native_graph_reads_capture_published_state_and_drain_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    read_kind: str,
    cancel_caller: bool,
) -> None:
    """The actual Rust read retains one snapshot while publication proceeds."""

    async def scenario() -> None:
        database, repositories = _postgres_repositories()
        release_native = threading.Event()
        operation: asyncio.Task[tuple[object, ...]] | None = None
        try:
            await database.initialize()
            await repositories.reader.state()
            await repositories.writer.start_rebuild("captured-run", 1)
            await repositories.writer.write_rebuild_batch(
                "captured-run", 1, _projection()
            )
            await repositories.writer.complete_rebuild("captured-run", 1)

            native_module = cast(NativeGraphReadModule, load_native_compute_module())
            loop = asyncio.get_running_loop()
            native_entered = asyncio.Event()
            gate_armed = threading.Event()
            native_requests: list[bytes] = []
            native_results: list[bytes] = []

            class GatedNativeGraphReadModule:
                def compute_contract_version(self) -> int:
                    return native_module.compute_contract_version()

                def read_graph_projection_json(self, payload: bytes) -> bytes:
                    native_requests.append(payload)
                    if gate_armed.is_set():
                        loop.call_soon_threadsafe(native_entered.set)
                        if not release_native.wait(timeout=5):
                            raise TimeoutError("test did not release native graph read")
                    result = native_module.read_graph_projection_json(payload)
                    native_results.append(result)
                    return result

            gated_module = GatedNativeGraphReadModule()
            monkeypatch.setattr(
                graph_reads_module,
                "load_native_compute_module",
                lambda: gated_module,
            )

            if read_kind == "related_notes":
                expected_old = await repositories.reader.related_notes("a", 10)
            else:
                expected_old = await repositories.reader.context_evidence(("a", "b"))

            async def read() -> tuple[object, ...]:
                if read_kind == "related_notes":
                    return await repositories.reader.related_notes("a", 10)
                return await repositories.reader.context_evidence(("a", "b"))

            gate_armed.set()
            operation = asyncio.create_task(read())
            await asyncio.wait_for(native_entered.wait(), timeout=5)
            responsive = asyncio.Event()
            asyncio.get_running_loop().call_soon(responsive.set)
            await asyncio.wait_for(responsive.wait(), timeout=5)

            if cancel_caller:
                operation.cancel()

            await repositories.writer.start_rebuild("new-empty-run", 1)
            await repositories.writer.write_rebuild_batch(
                "new-empty-run", 1, ObsidianGraphProjection()
            )
            await repositories.writer.complete_rebuild("new-empty-run", 1)
            if cancel_caller:
                cancellation_dispatched = asyncio.Event()
                asyncio.get_running_loop().call_soon(cancellation_dispatched.set)
                await asyncio.wait_for(cancellation_dispatched.wait(), timeout=5)
                assert not operation.done()
            release_native.set()

            if operation is None:
                raise AssertionError("native graph read task was not created")
            if cancel_caller:
                with pytest.raises(asyncio.CancelledError):
                    await operation
                assert native_results[1] == native_results[0]
            else:
                captured = await operation
                assert captured == expected_old
                assert native_results[1] == native_results[0]
            assert native_requests[1] == native_requests[0]

            current = await read()
            assert current == ()
            assert native_requests[2] != native_requests[1]
        finally:
            release_native.set()
            if operation is not None:
                await asyncio.gather(operation, return_exceptions=True)
            await database.shutdown()

    anyio.run(scenario)


def test_public_rebuild_adapter_fences_runs_versions_and_abort_state() -> None:
    """The public adapter preserves its single staging slot and abort semantics."""

    async def scenario() -> None:
        database, repositories = _postgres_repositories()
        await database.initialize()
        try:
            await repositories.reader.state()
            await repositories.writer.start_rebuild("valid-run", 1)
            with pytest.raises(RuntimeError, match="not active"):
                await repositories.writer.write_rebuild_batch(
                    "other-run", 1, _projection()
                )
            with pytest.raises(RuntimeError, match="not active"):
                await repositories.writer.write_rebuild_batch(
                    "valid-run", 2, _projection()
                )
            await repositories.writer.write_rebuild_batch("valid-run", 1, _projection())
            with pytest.raises(RuntimeError, match="not active"):
                await repositories.writer.complete_rebuild("valid-run", 2)
            with pytest.raises(RuntimeError, match="not active"):
                await repositories.writer.complete_rebuild("other-run", 1)
            await repositories.writer.abort_rebuild("unrelated-run")
            await repositories.writer.complete_rebuild("valid-run", 1)
            active = await repositories.reader.state()

            await repositories.writer.start_rebuild("waiting-run", 2)
            await repositories.writer.write_rebuild_batch(
                "waiting-run", 2, _projection()
            )
            await repositories.writer.start_rebuild("replacement-run", 3)
            with pytest.raises(RuntimeError, match="not active"):
                await repositories.writer.write_rebuild_batch(
                    "waiting-run", 2, _projection()
                )
            await repositories.writer.write_rebuild_batch(
                "replacement-run", 3, _projection()
            )
            await repositories.writer.abort_rebuild("unrelated-run")
            await repositories.writer.abort_rebuild("replacement-run")
            with pytest.raises(RuntimeError, match="not active"):
                await repositories.writer.complete_rebuild("replacement-run", 3)

            after_abort = await repositories.reader.state()
            assert after_abort == active
            assert after_abort.run_id == "valid-run"
        finally:
            await database.shutdown()

    anyio.run(scenario)
