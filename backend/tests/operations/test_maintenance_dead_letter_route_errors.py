"""HTTP error mapping for DI-wired maintenance dead-letter routes."""

from __future__ import annotations

import asyncio

import pytest
from dependency_injector import providers
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.main import app as main_app
from app.operations.application.maintenance_job_queue import (
    MaintenanceDeadLetterLifecycleConflictError,
    MaintenanceDeadLetterNotFoundError,
    MaintenanceDeadLetterSourceGoneError,
    MaintenanceQueueUnavailableError,
)
from app.operations.interface.routers.maintenance import (
    dead_letter_lifecycle_router,
    dead_letter_replay_router,
)

_RETIRE_BODY = {
    "reason": "operator decision",
    "classification": "OBSOLETE",
    "retired_by": "operator",
}


class _FailingDeadLetterEffects:
    """Fake effect boundary that fails every lifecycle and replay call."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    async def inspect(self, entry_id: str) -> object:
        raise self._error

    async def retry(self, entry_id: str, *, dry_run: bool, reason: str) -> object:
        raise self._error

    async def retire(
        self, entry_id: str, *, reason: str, classification: object, retired_by: str
    ) -> object:
        raise self._error

    async def replay_dead_letter(self, entry_id: str) -> object:
        raise self._error


@pytest.mark.parametrize(
    ("method", "path", "body", "error", "status_code", "detail"),
    [
        (
            "GET",
            "/dead-letters/7-0/inspect",
            None,
            MaintenanceDeadLetterNotFoundError("missing"),
            404,
            "Dead-letter entry was not found",
        ),
        (
            "GET",
            "/dead-letters/7-0",
            None,
            MaintenanceQueueUnavailableError("down"),
            503,
            "Redis maintenance queue is unavailable",
        ),
        (
            "POST",
            "/dead-letters/7-0/retry",
            {"reason": "operator decision"},
            MaintenanceDeadLetterLifecycleConflictError("lifecycle CAS lost"),
            409,
            "lifecycle CAS lost",
        ),
        (
            "POST",
            "/dead-letters/7-0/retire",
            _RETIRE_BODY,
            MaintenanceQueueUnavailableError("down"),
            503,
            "Maintenance DLQ archive or Redis cleanup is unavailable",
        ),
        (
            "POST",
            "/dead-letters/7-0/replay",
            None,
            MaintenanceDeadLetterSourceGoneError("trimmed"),
            409,
            "Dead-letter source entry is no longer available for replay",
        ),
    ],
)
def test_dead_letter_route_maps_effect_failure_to_stable_http_error(
    method: str,
    path: str,
    body: dict[str, str] | None,
    error: Exception,
    status_code: int,
    detail: str,
) -> None:
    """Each route keeps its own public status and detail for effect failures."""

    async def scenario() -> tuple[int, object]:
        api = FastAPI()
        api.include_router(dead_letter_lifecycle_router.router)
        api.include_router(dead_letter_replay_router.router)
        effects = providers.Object(_FailingDeadLetterEffects(error))
        container = main_app.state.container
        with (
            container.maintenance_dlq_service.override(effects),
            container.maintenance_dead_letter_writer.override(effects),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=api, raise_app_exceptions=False),
                base_url="http://test",
            ) as client:
                response = await client.request(
                    method, f"/operations/maintenance{path}", json=body
                )
        return response.status_code, response.json()

    actual_status, payload = asyncio.run(scenario())

    assert actual_status == status_code
    assert payload == {"detail": detail}
