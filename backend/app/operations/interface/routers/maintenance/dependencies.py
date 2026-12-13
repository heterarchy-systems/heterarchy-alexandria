"""Dependency guards for PostgreSQL maintenance job routes."""

from fastapi import HTTPException, status

from app.operations.application.maintenance_job_queue import MaintenanceJobSubmitter


def _required_submitter(
    submitter: MaintenanceJobSubmitter | None,
) -> MaintenanceJobSubmitter:
    """Require an active maintenance job queue submitter.

    Args:
        submitter: Optional injected maintenance queue submitter.

    Returns:
        Active MaintenanceJobSubmitter instance.

    Raises:
        HTTPException: 503 when maintenance queueing is disabled.
    """
    if submitter is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Maintenance queue is disabled",
        )
    return submitter
