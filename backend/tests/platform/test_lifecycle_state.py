"""Behavior tests for platform lifecycle dependency state."""

from __future__ import annotations

import pytest

from app.platform.lifecycle.dependency_health import (
    dependency_status_when_lifecycle_drains,
    dependency_status_when_marked_healthy,
)
from app.platform.lifecycle.dependency_health_enums import (
    DependencyHealthStatus,
    PlatformDependency,
)
from app.platform.lifecycle.dependency_status_store import DependencyStatusStore
from app.platform.lifecycle.lifecycle_enums import LifecycleStatus
from app.platform.lifecycle.state import LifecycleState


@pytest.mark.parametrize(
    ("current_status", "drained_status"),
    [
        (DependencyHealthStatus.DISABLED, DependencyHealthStatus.DISABLED),
        (DependencyHealthStatus.STARTING, DependencyHealthStatus.STARTING),
        (DependencyHealthStatus.OK, DependencyHealthStatus.DRAINING),
        (DependencyHealthStatus.DRAINING, DependencyHealthStatus.DRAINING),
        (DependencyHealthStatus.UNAVAILABLE, DependencyHealthStatus.UNAVAILABLE),
    ],
)
def test_dependency_drain_policy_preserves_only_non_healthy_states(
    current_status: DependencyHealthStatus,
    drained_status: DependencyHealthStatus,
) -> None:
    """Dependency drain policy only moves healthy dependencies into draining."""
    assert dependency_status_when_lifecycle_drains(current_status) is drained_status


def test_lifecycle_stopping_transition_rejects_healthy_dependency_readiness() -> None:
    """Healthy dependency reports stay draining while lifecycle is stopping."""
    lifecycle = LifecycleState()
    lifecycle.mark_running()
    lifecycle.mark_stopping()

    lifecycle.dependencies.mark_healthy(PlatformDependency.DATABASE)

    snapshot = lifecycle.snapshot()
    assert snapshot.status is LifecycleStatus.STOPPING
    assert snapshot.database_status is DependencyHealthStatus.DRAINING
    assert snapshot.ready is False
