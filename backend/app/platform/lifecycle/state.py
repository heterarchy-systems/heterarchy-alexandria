"""Process-local lifecycle state; every transition runs on the event loop."""

from __future__ import annotations

from dataclasses import dataclass

from app.platform.lifecycle.lifecycle_enums import (
    DatabaseHealthStatus,
    LifecycleStatus,
)


@dataclass(frozen=True, slots=True)
class LifecycleSnapshot:
    """Read-only lifecycle state."""

    status: LifecycleStatus
    database_status: DatabaseHealthStatus

    @property
    def ready(self) -> bool:
        """Whether the service may receive new traffic."""
        return (
            self.status is LifecycleStatus.RUNNING
            and self.database_status is DatabaseHealthStatus.OK
        )


class LifecycleState:
    """Track process lifecycle and database health."""

    def __init__(self) -> None:
        self._status = LifecycleStatus.STARTING
        self._database_status = DatabaseHealthStatus.STARTING

    def mark_running(self) -> None:
        """Transition to ``running``."""
        self._status = LifecycleStatus.RUNNING

    def mark_stopping(self) -> None:
        """Transition to ``stopping`` and drain a healthy database."""
        self._status = LifecycleStatus.STOPPING
        if self._database_status is DatabaseHealthStatus.OK:
            self._database_status = DatabaseHealthStatus.DRAINING

    def report_database(self, reachable: bool) -> None:
        """Record one database probe; a healthy report stays draining once stopping."""
        if not reachable:
            self._database_status = DatabaseHealthStatus.UNAVAILABLE
        elif self._status is LifecycleStatus.STOPPING:
            self._database_status = DatabaseHealthStatus.DRAINING
        else:
            self._database_status = DatabaseHealthStatus.OK

    def snapshot(self) -> LifecycleSnapshot:
        """Return the current state."""
        return LifecycleSnapshot(
            status=self._status, database_status=self._database_status
        )
