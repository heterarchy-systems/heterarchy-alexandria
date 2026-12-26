"""Shared index maintenance serialization contracts."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
import pytest
from tests.in_process_index_lock import create_test_index_maintenance_coordinator

from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
    IndexWriteProcessLock,
)
from app.shared.exceptions.common_exceptions import IndexMaintenanceConflictError


class _RecordingProcessLock:
    def __init__(self) -> None:
        self.calls: list[tuple[bool, bool]] = []

    @asynccontextmanager
    async def operation(self, *, wait: bool, shared: bool) -> AsyncIterator[None]:
        self.calls.append((wait, shared))
        yield


class _SequencedProcessLock(IndexWriteProcessLock):
    def __init__(self) -> None:
        self.calls: list[tuple[bool, bool]] = []
        self.blocked = anyio.Event()
        self.release = anyio.Event()

    @asynccontextmanager
    async def operation(self, wait: bool, shared: bool) -> AsyncIterator[None]:
        self.calls.append((wait, shared))
        if len(self.calls) == 1:
            raise BlockingIOError("another process owns the lock")
        if len(self.calls) == 2:
            self.blocked.set()
            await self.release.wait()
        yield


def test_coordinator_is_reentrant_for_one_task_and_rejects_parallel_work() -> None:
    """Nested work may proceed, while a second operation fails fast."""

    async def scenario() -> tuple[str, str]:
        coordinator = create_test_index_maintenance_coordinator()
        entered = anyio.Event()
        release = anyio.Event()
        conflict = ""

        async def first() -> None:
            async with (
                coordinator.operation("vault_reindex"),
                coordinator.operation("embedding_reindex"),
            ):
                entered.set()
                await release.wait()

        async def second() -> None:
            nonlocal conflict
            await entered.wait()
            with pytest.raises(IndexMaintenanceConflictError) as exc_info:
                async with coordinator.operation("graph_rebuild"):
                    raise AssertionError("parallel maintenance unexpectedly entered")
            conflict = str(exc_info.value)
            release.set()

        async with anyio.create_task_group() as group:
            group.start_soon(first)
            group.start_soon(second)
        return conflict, coordinator.active_operation or ""

    conflict, active = anyio.run(scenario)

    assert "vault_reindex" in conflict
    assert "graph_rebuild" in conflict
    assert active == ""


def test_write_operation_waits_until_active_maintenance_releases() -> None:
    """Canonical writes queue instead of racing an active maintenance writer."""

    async def scenario() -> list[str]:
        coordinator = create_test_index_maintenance_coordinator()
        maintenance_entered = anyio.Event()
        release_maintenance = anyio.Event()
        write_entered = anyio.Event()
        events: list[str] = []

        async def maintenance() -> None:
            async with coordinator.operation("vault_reindex"):
                events.append("maintenance-entered")
                maintenance_entered.set()
                await release_maintenance.wait()
                events.append("maintenance-released")

        async def writer() -> None:
            await maintenance_entered.wait()
            async with coordinator.write_operation("obsidian_note_write"):
                events.append("write-entered")
                write_entered.set()

        async with anyio.create_task_group() as group:
            group.start_soon(maintenance)
            group.start_soon(writer)
            await maintenance_entered.wait()
            with anyio.move_on_after(0.05):
                await write_entered.wait()
            assert not write_entered.is_set()
            release_maintenance.set()

        return events

    events = anyio.run(scenario)

    assert events == [
        "maintenance-entered",
        "maintenance-released",
        "write-entered",
    ]


def test_postgres_mode_allows_independent_short_writes_to_overlap() -> None:
    """Compatible short writers should not be globally serialized on PostgreSQL."""

    async def scenario() -> tuple[int, list[str]]:
        coordinator = create_test_index_maintenance_coordinator(
            allow_concurrent_writes=True
        )
        first_entered = anyio.Event()
        second_entered = anyio.Event()
        release = anyio.Event()
        active = 0
        peak_active = 0
        events: list[str] = []

        async def writer(name: str, entered: anyio.Event) -> None:
            nonlocal active, peak_active
            async with coordinator.write_operation(name):
                active += 1
                peak_active = max(peak_active, active)
                events.append(f"{name}-entered")
                entered.set()
                await release.wait()
                active -= 1
                events.append(f"{name}-released")

        async with anyio.create_task_group() as group:
            group.start_soon(writer, "writer-a", first_entered)
            group.start_soon(writer, "writer-b", second_entered)
            await first_entered.wait()
            await second_entered.wait()
            release.set()

        return peak_active, events

    peak_active, events = anyio.run(scenario)

    assert peak_active == 2
    assert {event for event in events if event.endswith("-entered")} == {
        "writer-a-entered",
        "writer-b-entered",
    }


def test_waiting_maintenance_prevents_new_writer_starvation() -> None:
    """Once maintenance queues, later writers should wait behind it."""

    async def scenario() -> list[str]:
        coordinator = create_test_index_maintenance_coordinator(
            allow_concurrent_writes=True
        )
        first_writer_entered = anyio.Event()
        release_first_writer = anyio.Event()
        maintenance_entered = anyio.Event()
        release_maintenance = anyio.Event()
        later_writer_entered = anyio.Event()
        events: list[str] = []

        async def first_writer() -> None:
            async with coordinator.write_operation("writer-a"):
                events.append("writer-a-entered")
                first_writer_entered.set()
                await release_first_writer.wait()
                events.append("writer-a-released")

        async def maintenance() -> None:
            await first_writer_entered.wait()
            async with coordinator.operation("vault-reindex", wait=True):
                events.append("maintenance-entered")
                maintenance_entered.set()
                await release_maintenance.wait()
                events.append("maintenance-released")

        async def later_writer() -> None:
            await first_writer_entered.wait()
            await anyio.sleep(0)
            async with coordinator.write_operation("writer-b"):
                events.append("writer-b-entered")
                later_writer_entered.set()

        async with anyio.create_task_group() as group:
            group.start_soon(first_writer)
            group.start_soon(maintenance)
            await first_writer_entered.wait()
            await anyio.sleep(0)
            group.start_soon(later_writer)
            with anyio.move_on_after(0.05):
                await later_writer_entered.wait()
            assert not later_writer_entered.is_set()
            release_first_writer.set()
            await maintenance_entered.wait()
            with anyio.move_on_after(0.05):
                await later_writer_entered.wait()
            assert not later_writer_entered.is_set()
            release_maintenance.set()

        return events

    events = anyio.run(scenario)

    assert events == [
        "writer-a-entered",
        "writer-a-released",
        "maintenance-entered",
        "maintenance-released",
        "writer-b-entered",
    ]


def test_cancelling_last_waiting_maintenance_wakes_shared_writers() -> None:
    """All queued shared writers proceed when the last exclusive waiter cancels."""

    async def scenario() -> tuple[int, str | None]:
        coordinator = create_test_index_maintenance_coordinator(
            allow_concurrent_writes=True
        )
        first_shared_entered = anyio.Event()
        release_first_shared = anyio.Event()
        exclusive_started = anyio.Event()
        later_shared_a_started = anyio.Event()
        later_shared_b_started = anyio.Event()
        later_shared_a_entered = anyio.Event()
        later_shared_b_entered = anyio.Event()
        release_later_shared_a = anyio.Event()
        release_later_shared_b = anyio.Event()
        entered_before_release = 0

        async def scheduling_barrier() -> None:
            loop = asyncio.get_running_loop()
            barrier: asyncio.Future[None] = loop.create_future()
            loop.call_soon(barrier.set_result, None)
            await barrier

        async def first_shared() -> None:
            async with coordinator.write_operation("first-shared"):
                first_shared_entered.set()
                await release_first_shared.wait()

        async def exclusive() -> None:
            exclusive_started.set()
            async with coordinator.operation("maintenance", wait=True):
                raise AssertionError("exclusive operation unexpectedly entered")

        async def later_shared(
            name: str,
            started: anyio.Event,
            entered: anyio.Event,
            release: anyio.Event,
        ) -> None:
            started.set()
            async with coordinator.write_operation(name):
                entered.set()
                await release.wait()

        async with asyncio.TaskGroup() as group:
            try:
                group.create_task(first_shared())
                await first_shared_entered.wait()
                exclusive_task = group.create_task(exclusive())
                await exclusive_started.wait()
                await scheduling_barrier()
                group.create_task(
                    later_shared(
                        "later-shared-a",
                        later_shared_a_started,
                        later_shared_a_entered,
                        release_later_shared_a,
                    )
                )
                await later_shared_a_started.wait()
                await scheduling_barrier()
                group.create_task(
                    later_shared(
                        "later-shared-b",
                        later_shared_b_started,
                        later_shared_b_entered,
                        release_later_shared_b,
                    )
                )
                await later_shared_b_started.wait()
                await scheduling_barrier()
                assert not later_shared_a_entered.is_set()
                assert not later_shared_b_entered.is_set()

                exclusive_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await exclusive_task
                await scheduling_barrier()
                await scheduling_barrier()
                entered_before_release = sum(
                    (
                        later_shared_a_entered.is_set(),
                        later_shared_b_entered.is_set(),
                    )
                )
            finally:
                release_first_shared.set()
                release_later_shared_a.set()
                release_later_shared_b.set()

        assert entered_before_release == 2
        return entered_before_release, coordinator.active_operation

    entered_before_release, active = anyio.run(scenario)

    assert entered_before_release == 2
    assert active is None


def test_process_lock_busy_and_cancellation_release_local_lease() -> None:
    """External lock failure and cancellation leave the local lease reusable."""

    async def scenario() -> tuple[list[tuple[bool, bool]], str | None]:
        process_lock = _SequencedProcessLock()
        coordinator = IndexMaintenanceCoordinator(process_lock=process_lock)

        with pytest.raises(IndexMaintenanceConflictError) as busy_info:
            async with coordinator.operation("busy", wait=False):
                raise AssertionError("busy external lock unexpectedly entered")
        assert isinstance(busy_info.value.__cause__, BlockingIOError)
        assert coordinator.active_operation is None

        async def cancelled_operation() -> None:
            async with coordinator.operation("cancelled", wait=True):
                raise AssertionError("cancelled external lock unexpectedly entered")

        async with asyncio.TaskGroup() as group:
            cancelled_task = group.create_task(cancelled_operation())
            try:
                await process_lock.blocked.wait()
                cancelled_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await cancelled_task
                assert coordinator.active_operation is None

                async with coordinator.operation("after-cancel", wait=False):
                    assert coordinator.active_operation == "after-cancel"
            finally:
                process_lock.release.set()

        return process_lock.calls, coordinator.active_operation

    calls, active = anyio.run(scenario)

    assert calls == [(False, False), (True, False), (False, False)]
    assert active is None


def test_second_cancellation_during_release_does_not_leak_the_lease() -> None:
    """A task cancelled again while its release waits for the lock still releases."""

    async def scenario() -> str | None:
        coordinator = create_test_index_maintenance_coordinator()
        entered = asyncio.Event()

        async def holder() -> None:
            async with coordinator.operation("holder"):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(holder())
        await entered.wait()
        async with coordinator._local_state._condition:
            task.cancel()
            for _ in range(3):
                await asyncio.sleep(0)
            assert not task.done()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        async with coordinator.operation("next", wait=False):
            return coordinator.active_operation

    assert anyio.run(scenario) == "next"


def test_process_lock_does_not_relabel_body_blocking_io_error() -> None:
    """A caller's BlockingIOError is not a process-lock acquisition failure."""

    async def scenario() -> tuple[BlockingIOError, str | None]:
        coordinator = IndexMaintenanceCoordinator(process_lock=_RecordingProcessLock())
        body_error = BlockingIOError("operation body failed")

        with pytest.raises(BlockingIOError) as exc_info:
            async with coordinator.operation("body", wait=False):
                raise body_error

        assert exc_info.value is body_error
        assert coordinator.active_operation is None
        async with coordinator.operation("after-body-error", wait=False):
            assert coordinator.active_operation == "after-body-error"
        return exc_info.value, coordinator.active_operation

    body_error, active = anyio.run(scenario)

    assert str(body_error) == "operation body failed"
    assert active is None


def test_shared_writer_cannot_upgrade_to_exclusive_maintenance() -> None:
    """A nested maintenance step must enter through an exclusive outer operation."""

    async def scenario() -> str:
        coordinator = create_test_index_maintenance_coordinator(
            allow_concurrent_writes=True
        )
        async with coordinator.write_operation("note-write"):
            with pytest.raises(RuntimeError) as exc_info:
                async with coordinator.operation("vault-reindex", wait=True):
                    raise AssertionError("shared lease unexpectedly upgraded")
        return str(exc_info.value)

    error = anyio.run(scenario)

    assert "cannot upgrade from shared to exclusive" in error


def test_process_lock_receives_shared_and_exclusive_modes() -> None:
    """The coordinator should propagate the narrowest cross-process lock mode."""

    async def scenario() -> list[tuple[bool, bool]]:
        process_lock = _RecordingProcessLock()
        coordinator = IndexMaintenanceCoordinator(
            process_lock=process_lock,
            allow_concurrent_writes=True,
        )
        async with coordinator.write_operation("note-write"):
            pass
        async with coordinator.operation("vault-reindex", wait=False):
            pass
        return process_lock.calls

    calls = anyio.run(scenario)

    assert calls == [(True, True), (False, False)]
