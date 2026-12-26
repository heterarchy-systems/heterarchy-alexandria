"""Register FastAPI health check endpoints."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, status
from fastapi.responses import Response

from app.platform.lifecycle.state import LifecycleState
from app.platform.schemas.health_schema import (
    LiveHealthPayload,
    ReadyHealthPayload,
    ready_payload_from_snapshot,
)
from app.shared.serialization.model_codec import dumps_model
from app.shared.utils.http_helpers.response_headers import json_response

DependencyHealthRefresher = Callable[[], Awaitable[None]]


def install_health_routes(
    app: FastAPI,
    lifecycle: LifecycleState,
    refresh_dependency_health: DependencyHealthRefresher,
) -> None:
    """Register FastAPI health endpoints on the application.

    Args:
        refresh_dependency_health: Required callback to refresh dependency status before ready.
    """

    @app.get("/health/live", response_model=LiveHealthPayload)
    def get_health_live() -> Response:
        """Return process liveness health response.

        Args:
            None.

        Returns:
            Return value.
        """
        payload = LiveHealthPayload(status="ok")
        return json_response(
            payload=dumps_model(payload),
            status_code=status.HTTP_200_OK,
            headers=None,
        )

    @app.get("/health/ready", response_model=ReadyHealthPayload)
    async def get_health_ready() -> Response:
        """Return readiness status for receiving new traffic.

        Args:
            None.

        Returns:
            Return value.
        """
        await refresh_dependency_health()
        snapshot = lifecycle.snapshot()
        payload = ready_payload_from_snapshot(snapshot)
        return json_response(
            payload=dumps_model(payload),
            status_code=(
                status.HTTP_200_OK
                if snapshot.ready
                else status.HTTP_503_SERVICE_UNAVAILABLE
            ),
            headers=None,
        )
