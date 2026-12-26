"""Explicit in-process-only index lease for isolated unit tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
    IndexWriteProcessLock,
)


class InProcessOnlyLock(IndexWriteProcessLock):
    """No-op cross-process lease permitted exclusively inside isolated unit tests."""

    @asynccontextmanager
    async def operation(self, wait: bool, shared: bool) -> AsyncGenerator[None]:
        """Yield without acquiring a cross-process advisory lock."""
        del wait, shared
        yield


def create_test_index_maintenance_coordinator(
    *,
    allow_concurrent_writes: bool = False,
) -> IndexMaintenanceCoordinator:
    """Create a task-local coordinator explicitly scoped to one test process."""
    return IndexMaintenanceCoordinator(
        process_lock=InProcessOnlyLock(),
        allow_concurrent_writes=allow_concurrent_writes,
    )
