"""Process lifecycle and database health states."""

from __future__ import annotations

from enum import StrEnum


class LifecycleStatus(StrEnum):
    """Lifecycle status values for the service."""

    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"


class DatabaseHealthStatus(StrEnum):
    """Database health as reported by the readiness endpoint."""

    STARTING = "starting"
    OK = "ok"
    DRAINING = "draining"
    UNAVAILABLE = "unavailable"
