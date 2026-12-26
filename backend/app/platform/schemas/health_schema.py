"""Health check endpoint response payload models."""

from __future__ import annotations

from pydantic import ConfigDict, StrictStr

from app.platform.lifecycle.lifecycle_enums import (
    DatabaseHealthStatus,
    LifecycleStatus,
)
from app.platform.lifecycle.state import LifecycleSnapshot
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


def ready_payload_from_snapshot(snapshot: LifecycleSnapshot) -> ReadyHealthPayload:
    """Build the readiness payload from a lifecycle snapshot."""
    running = snapshot.status is LifecycleStatus.RUNNING
    return ReadyHealthPayload(
        status="ok" if snapshot.ready else "not_ready",
        checks=ReadyHealthChecksPayload(
            app="ok" if running else snapshot.status.value,
            database=snapshot.database_status.value,
        ),
        reason=(
            "database_unavailable"
            if snapshot.database_status is DatabaseHealthStatus.UNAVAILABLE
            else None
        ),
    )
