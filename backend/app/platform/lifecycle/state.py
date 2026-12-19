"""In-memory process-local lifecycle state management.

This state is shared only within a single Python process. In uvicorn/gunicorn
multi-worker mode, each worker has its own lifecycle state.
"""

from __future__ import annotations

from datetime import UTC, datetime
from threading import Lock

from app.platform.lifecycle.dependency_health_enums import (
    DependencyHealthStatus as DependencyHealthStatus,
)
from app.platform.lifecycle.dependency_lifecycle_controller import (
    DependencyLifecycleController,
)
from app.platform.lifecycle.dependency_status_store import DependencyStatusStore
from app.platform.lifecycle.lifecycle_enums import LifecycleStatus
from app.platform.lifecycle.snapshot import (
    LifecycleSnapshot,
    lifecycle_accepts_traffic,
)


class LifecycleState:
    """Track process lifecycle and expose focused dependency transitions."""

    def __init__(self, started_at: datetime | None = None) -> None:
        """Initialize lifecycle state.

        Args:
            started_at: Process start timestamp, defaults to current UTC time.
        """
        self._lock = Lock()
        self._started_at = started_at or datetime.now(UTC)
        self._status = LifecycleStatus.STARTING
        self._dependencies = DependencyStatusStore()
        self._dependency_controller = DependencyLifecycleController(
            store=self._dependencies,
            lock=self._lock,
            lifecycle_accepts_traffic=self._lifecycle_accepts_traffic,
        )

    @property
    def dependencies(self) -> DependencyLifecycleController:
        """Return lifecycle-aware dependency transitions.

        Returns:
            Dependency transition controller bound to this state and lock.
        """
        return self._dependency_controller

    def mark_running(self) -> None:
        """Transition state to ``running``."""
        with self._lock:
            self._status = LifecycleStatus.RUNNING

    def mark_stopping(self) -> None:
        """Transition state to ``stopping`` and drain healthy dependencies."""
        with self._lock:
            self._dependencies.mark_all_draining()
            self._status = LifecycleStatus.STOPPING

    def snapshot(self) -> LifecycleSnapshot:
        """Return a read-only snapshot of current lifecycle state.

        Returns:
            Current lifecycle snapshot.
        """
        with self._lock:
            return LifecycleSnapshot(
                status=self._status,
                database_status=self._dependencies.database_status,
                started_at=self._started_at,
            )

    def _lifecycle_accepts_traffic(self) -> bool:
        """Return whether lifecycle accepts traffic.

        Returns:
            Whether lifecycle accepts traffic.
        """
        return lifecycle_accepts_traffic(self._status)
