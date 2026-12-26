"""Dependency guards for PostgreSQL maintenance job routes."""

from fastapi import HTTPException, status

from app.operations.application.maintenance_job_queue import MaintenanceJobSubmitter
from app.platform.composition.operations import (
    DisabledMaintenanceQueue,
    MaintenanceQueueState,
)


def _required_submitter(
    queue_state: MaintenanceQueueState,
) -> MaintenanceJobSubmitter:
    """Require an active maintenance job queue submitter.

    Raises:
        HTTPException: 503 when maintenance queueing is disabled.
    """
    if isinstance(queue_state, DisabledMaintenanceQueue):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Maintenance queue is disabled",
        )
    return queue_state.queue
