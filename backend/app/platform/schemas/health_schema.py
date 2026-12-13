"""Health check endpoint response payload models."""

from __future__ import annotations

from pydantic import ConfigDict, StrictStr

from app.platform.lifecycle.dependency_health_enums import DependencyHealthStatus
from app.platform.lifecycle.lifecycle_enums import LifecycleStatus
from app.platform.lifecycle.snapshot import LifecycleSnapshot
from app.shared.schemas.common_schemas import StrictSchemaModel


class HealthPayloadModel(StrictSchemaModel):
    """Common Pydantic settings shared by health payload models."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
    )


class LiveHealthPayload(HealthPayloadModel):
    """Response payload for process liveness."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"status": "ok"},
            ],
        },
    )

    status: StrictStr


class ReadyHealthChecksPayload(HealthPayloadModel):
    """Dependency check status used by readiness endpoint."""

    app: StrictStr
    database: StrictStr


class ReadyHealthPayload(HealthPayloadModel):
    """Response payload for readiness endpoint."""

    status: StrictStr
    checks: ReadyHealthChecksPayload
    reason: StrictStr | None


def app_check_from_status(status: LifecycleStatus) -> str:
    """Convert lifecycle status to an app check string.

    Args:
        status: Current lifecycle status.

    Returns:
        Normalized app check string.
    """
    if status is LifecycleStatus.RUNNING:
        return "ok"
    return status.value


def dependency_check_from_status(status: DependencyHealthStatus) -> str:
    """Convert dependency status to a check string.

    Args:
        status: Dependency health status.

    Returns:
        Normalized dependency check string.
    """
    return status.value


def ready_payload_from_snapshot(snapshot: LifecycleSnapshot) -> ReadyHealthPayload:
    """Build ready payload from a lifecycle snapshot.

    Args:
        snapshot: Read-only lifecycle state snapshot.

    Returns:
        Serialized readiness health payload.
    """
    app_check = app_check_from_status(snapshot.status)
    database_check = dependency_check_from_status(snapshot.database_status)
    if snapshot.ready:
        return ReadyHealthPayload(
            status="ok",
            checks=ReadyHealthChecksPayload(
                app=app_check,
                database=database_check,
            ),
            reason=None,
        )

    status = "draining" if snapshot.draining else "not_ready"
    reason = snapshot.drain_reason
    if reason is None:
        reason = _dependency_unavailable_reason(snapshot)
    return ReadyHealthPayload(
        status=status,
        checks=ReadyHealthChecksPayload(
            app=app_check,
            database=database_check,
        ),
        reason=reason,
    )


def _dependency_unavailable_reason(snapshot: LifecycleSnapshot) -> str | None:
    """Return the failure reason code when a required dependency is unavailable.

    Args:
        snapshot: Current lifecycle snapshot.

    Returns:
        Reason code string, or None when no dependency is marked unavailable.
    """
    if snapshot.database_status is DependencyHealthStatus.UNAVAILABLE:
        return "database_unavailable"
    return None
