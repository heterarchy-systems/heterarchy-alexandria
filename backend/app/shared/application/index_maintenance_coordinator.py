"""Concurrency coordination for rebuildable index write operations."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from app.shared.application.index_maintenance_enums import IndexLeaseMode
from app.shared.exceptions.common_exceptions import IndexMaintenanceConflictError


class IndexWriteProcessLock(ABC):
    """Cross-process shared/exclusive lease for one rebuildable index database."""

    @abstractmethod
    def operation(
        self,
        wait: bool,
        shared: bool,
    ) -> AbstractAsyncContextManager[None]:
        """Return one cross-process lease context.

        Args:
            wait: Whether to wait for another process to release.
            shared: Whether compatible short writers may enter concurrently.

        Returns:
            Async context manager that owns the cross-process lease.
        """


@dataclass(slots=True)
class _TaskLease:
    mode: IndexLeaseMode
    name: str
    depth: int = 1


@dataclass(frozen=True, slots=True)
class _LocalLeaseAcquisition:
    outermost: bool
    mode: IndexLeaseMode


class _LocalIndexLeaseState:
    """Own task-local admission state for one index maintenance coordinator."""

    def __init__(self) -> None:
        """Initialize the existing local lease condition and counters."""
        self._condition = asyncio.Condition()
        self._task_leases: dict[int, _TaskLease] = {}
        self._exclusive_owner_task_id: int | None = None
        self._active_shared_count = 0
        self._waiting_exclusive_count = 0
        self._active_operation: str | None = None

    @property
    def active_operation(self) -> str | None:
        """Return the exclusive or oldest active operation name.

        Returns:
            Active operation name, or ``None`` when the lanes are idle.
        """
        if self._active_operation is not None:
            return self._active_operation
        return next(
            (lease.name for lease in self._task_leases.values()),
            None,
        )

    async def acquire(
        self,
        task_id: int,
        name: str,
        wait: bool,
        requested_mode: IndexLeaseMode,
    ) -> _LocalLeaseAcquisition:
        """Acquire or reenter one task-local lease.

        Args:
            task_id: Identifier for the asyncio task requesting the lease.
            name: Stable name for the requested maintenance operation.
            wait: Whether an exclusive request waits for active local work.
            requested_mode: Requested shared or exclusive lease mode.

        Returns:
            Whether this acquisition is outermost and its effective lease mode.
        """
        async with self._condition:
            existing = self._task_leases.get(task_id)
            if existing is not None:
                if (
                    existing.mode is IndexLeaseMode.SHARED
                    and requested_mode is IndexLeaseMode.EXCLUSIVE
                ):
                    raise RuntimeError(
                        "index lease cannot upgrade from shared to exclusive; "
                        "enter the outer operation as exclusive"
                    )
                existing.depth += 1
                return _LocalLeaseAcquisition(
                    outermost=False,
                    mode=existing.mode,
                )

            if requested_mode is IndexLeaseMode.SHARED:
                await self._acquire_shared(task_id=task_id, name=name)
                return _LocalLeaseAcquisition(
                    outermost=True,
                    mode=IndexLeaseMode.SHARED,
                )

            await self._acquire_exclusive(
                task_id=task_id,
                name=name,
                wait=wait,
            )
            return _LocalLeaseAcquisition(
                outermost=True,
                mode=IndexLeaseMode.EXCLUSIVE,
            )

    async def _acquire_shared(self, task_id: int, name: str) -> None:
        """Wait until shared writers are admitted, then register this task.

        Args:
            task_id: Identifier for the task requesting the lease.
            name: Stable name for the requested write operation.
        """
        while (
            self._exclusive_owner_task_id is not None
            or self._waiting_exclusive_count > 0
        ):
            await self._condition.wait()
        self._task_leases[task_id] = _TaskLease(
            mode=IndexLeaseMode.SHARED,
            name=name,
        )
        self._active_shared_count += 1

    async def _acquire_exclusive(
        self,
        task_id: int,
        name: str,
        wait: bool,
    ) -> None:
        """Wait for local work to drain, then publish exclusive ownership.

        Args:
            task_id: Identifier for the task requesting the lease.
            name: Stable name for the requested operation.
            wait: Whether this request waits for active local work.
        """
        if not self._exclusive_available():
            if not wait:
                active = self.active_operation or "concurrent index writes"
                raise IndexMaintenanceConflictError(
                    f"index maintenance '{name}' cannot start while '{active}' is active"
                )
            self._waiting_exclusive_count += 1
            try:
                while not self._exclusive_available():
                    await self._condition.wait()
            finally:
                self._waiting_exclusive_count -= 1
                self._condition.notify_all()
        self._task_leases[task_id] = _TaskLease(
            mode=IndexLeaseMode.EXCLUSIVE,
            name=name,
        )
        self._exclusive_owner_task_id = task_id
        self._active_operation = name

    def _exclusive_available(self) -> bool:
        """Return whether no task currently owns a local lease.

        Returns:
            Whether exclusive local admission is available.
        """
        return self._exclusive_owner_task_id is None and self._active_shared_count == 0

    async def release(self, task_id: int) -> None:
        """Release one nesting level and notify tasks when a lease ends.

        Args:
            task_id: Identifier for the task whose lease is released.

        Raises:
            RuntimeError: If the task has no matching lease.
        """
        async with self._condition:
            lease = self._task_leases.get(task_id)
            if lease is None:
                raise RuntimeError("index lease release without matching acquisition")
            lease.depth -= 1
            if lease.depth > 0:
                return
            del self._task_leases[task_id]
            if lease.mode is IndexLeaseMode.EXCLUSIVE:
                self._exclusive_owner_task_id = None
                self._active_operation = None
            else:
                self._active_shared_count -= 1
            self._condition.notify_all()


class IndexMaintenanceCoordinator:
    """Coordinate short writers with exclusive maintenance operations.

    The coordinator may enable concurrent PostgreSQL
    short writers while rebuild, reindex, and graph-maintenance operations acquire
    an exclusive lane. Exclusive waiters are preferred so a steady write stream
    cannot starve maintenance. One asyncio task may re-enter its current lease, but
    a shared lease may not be upgraded to exclusive inside the same task.
    """

    def __init__(
        self,
        process_lock: IndexWriteProcessLock | None = None,
        allow_concurrent_writes: bool = False,
    ) -> None:
        """Initialize the local admission state and optional process lock.

        Args:
            process_lock: Optional database-specific cross-process lock.
            allow_concurrent_writes: Whether short writers use compatible shared locks.
        """
        self._local_state = _LocalIndexLeaseState()
        self._process_lock = process_lock
        self._allow_concurrent_writes = allow_concurrent_writes

    @property
    def active_operation(self) -> str | None:
        """Return the current exclusive or oldest active operation name.

        Returns:
            Active operation name, or ``None`` when the coordinator is idle.
        """
        return self._local_state.active_operation

    @asynccontextmanager
    async def operation(
        self,
        name: str,
        wait: bool = False,
    ) -> AsyncGenerator[None]:
        """Enter one exclusive maintenance operation.

        Args:
            name: Stable name for the requested maintenance operation.
            wait: Queue behind active work instead of failing fast.

        Yields:
            Control while the current task owns the exclusive lane.
        """
        async with self._lease(
            name=name,
            wait=wait,
            requested_mode=IndexLeaseMode.EXCLUSIVE,
        ):
            yield

    @asynccontextmanager
    async def write_operation(self, name: str) -> AsyncGenerator[None]:
        """Enter one short shared or serialized write operation.

        Args:
            name: Stable name for the canonical or index write.

        Yields:
            Control while the write owns its configured local and process lease.
        """
        requested_mode = (
            IndexLeaseMode.SHARED
            if self._allow_concurrent_writes
            else IndexLeaseMode.EXCLUSIVE
        )
        async with self._lease(
            name=name,
            wait=True,
            requested_mode=requested_mode,
        ):
            yield

    @asynccontextmanager
    async def _lease(
        self,
        name: str,
        wait: bool,
        requested_mode: IndexLeaseMode,
    ) -> AsyncGenerator[None]:
        """Hold the task-local lease and, for outermost work, the process lease.

        Args:
            name: Stable name for the operation.
            wait: Whether the process lock waits for another process.
            requested_mode: Requested shared or exclusive lease mode.

        Yields:
            Control while the current task owns the effective lease.

        Raises:
            RuntimeError: If no asyncio task is active.
            IndexMaintenanceConflictError: If the process lock is busy.
        """
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("index maintenance requires an active asyncio task")
        task_id = id(task)
        acquisition = await self._local_state.acquire(
            task_id=task_id,
            name=name,
            wait=wait,
            requested_mode=requested_mode,
        )
        try:
            if not acquisition.outermost or self._process_lock is None:
                yield
                return
            async with AsyncExitStack() as stack:
                try:
                    await stack.enter_async_context(
                        self._process_lock.operation(
                            wait=wait,
                            shared=acquisition.mode is IndexLeaseMode.SHARED,
                        )
                    )
                except BlockingIOError as exc:
                    raise IndexMaintenanceConflictError(
                        f"index maintenance '{name}' cannot start because another "
                        "process owns an incompatible index lease"
                    ) from exc
                yield
        finally:
            await self._local_state.release(task_id=task_id)
