"""Readiness reflects the configured PostgreSQL database resource and its lifecycle."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession
from tests.config_test_data import application_container

from app.main import create_app
from app.platform.lifecycle.lifecycle_enums import (
    DatabaseHealthStatus,
    LifecycleStatus,
)
from app.platform.lifecycle.state import LifecycleState
from app.shared.infrastructure.database import Database


class _DatabaseProbe:
    """Controllable probe tracking Database.ping and shutdown readiness state."""

    def __init__(self, outcome: bool | BaseException) -> None:
        self.outcome = outcome
        self.closed = False
        self.ready_at_close: bool | None = None
        self.is_ready: Callable[[], bool] = lambda: False


@pytest.fixture
def database_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    restore_default_app_wiring: None,
) -> tuple[FastAPI, _DatabaseProbe]:
    probe = _DatabaseProbe(True)
    original_shutdown = Database.shutdown

    async def fake_ping(_database: Database) -> bool:
        if isinstance(probe.outcome, BaseException):
            raise probe.outcome
        return probe.outcome

    async def tracked_shutdown(database: Database) -> None:
        probe.ready_at_close = probe.is_ready()
        probe.closed = True
        await original_shutdown(database)

    monkeypatch.setattr(Database, "ping", fake_ping)
    monkeypatch.setattr(Database, "shutdown", tracked_shutdown)
    application = create_app(
        application_container(
            rag_embedding_recovery_on_startup=False,
            obsidian_vault_path=str(tmp_path / "vault"),
            obsidian_vault_config_path=str(tmp_path / "vault-config.json"),
        )
    )
    probe.is_ready = lambda: application.state.lifecycle.snapshot().ready
    return application, probe


@pytest.mark.parametrize(
    ("outcome", "expected_status", "expected_db"),
    [
        (True, 200, "ok"),
        (False, 503, "unavailable"),
    ],
)
def test_configured_database_is_probed_at_startup_and_on_health_requests(
    database_app: tuple[FastAPI, _DatabaseProbe],
    outcome: bool,
    expected_status: int,
    expected_db: str,
) -> None:
    application, probe = database_app
    probe.outcome = outcome
    with TestClient(application, base_url="http://localhost") as client:
        assert (
            application.state.lifecycle.snapshot().database_status.value == expected_db
        )
        ready = client.get("/health/ready")
        assert ready.status_code == expected_status
        assert "redis" not in ready.json()["checks"]
        assert ready.json()["checks"]["database"] == expected_db
        assert ready.json()["reason"] == (
            None if expected_status == 200 else "database_unavailable"
        )
    assert probe.closed


def test_readiness_recovers_after_database_returns(
    database_app: tuple[FastAPI, _DatabaseProbe],
) -> None:
    application, probe = database_app
    with TestClient(application, base_url="http://localhost") as client:
        probe.outcome = False
        assert client.get("/health/ready").status_code == 503
        probe.outcome = True
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json()["checks"] == {"app": "ok", "database": "ok"}
        application.state.lifecycle.mark_stopping()
        assert client.get("/health/ready").status_code == 503
        assert (
            application.state.lifecycle.snapshot().database_status
            is DatabaseHealthStatus.DRAINING
        )


def test_shutdown_stops_readiness_before_closing_database(
    database_app: tuple[FastAPI, _DatabaseProbe],
) -> None:
    application, probe = database_app
    with TestClient(application):
        assert application.state.lifecycle.snapshot().ready
    assert probe.closed
    assert probe.ready_at_close is False


def test_reentered_lifespan_refreshes_dependencies_before_yield(
    database_app: tuple[FastAPI, _DatabaseProbe],
) -> None:
    application, _probe = database_app
    for _ in range(2):
        with TestClient(application):
            snapshot = application.state.lifecycle.snapshot()
            assert snapshot.ready
            assert snapshot.database_status is DatabaseHealthStatus.OK


def test_failed_startup_closes_initialized_resources(
    database_app: tuple[FastAPI, _DatabaseProbe],
) -> None:
    application, probe = database_app
    probe.outcome = RuntimeError("startup probe failed")
    with (
        pytest.raises(RuntimeError, match="startup probe failed"),
        TestClient(application),
    ):
        pass
    assert probe.closed
    assert not application.state.lifecycle.snapshot().ready


def test_database_probe_cancellation_propagates_and_closes_resources(
    database_app: tuple[FastAPI, _DatabaseProbe],
) -> None:
    application, probe = database_app
    probe.outcome = asyncio.CancelledError()

    async def scenario() -> None:
        with pytest.raises(asyncio.CancelledError):
            async with application.router.lifespan_context(application):
                pass

    anyio.run(scenario)
    assert probe.closed
    assert not application.state.lifecycle.snapshot().ready


def test_shutdown_preserves_caller_cancellation_during_recovery_cleanup(
    database_app: tuple[FastAPI, _DatabaseProbe],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_app, probe = database_app
    application = create_app(
        application_container(
            **base_app.state.container.vault_config().model_dump(),
            rag_embedding_recovery_on_startup=True,
        )
    )
    probe.is_ready = lambda: application.state.lifecycle.snapshot().ready
    original_session = Database.request_session

    async def scenario() -> None:
        recovery_started = asyncio.Event()
        recovery_cleaning = asyncio.Event()
        lifespan_started = asyncio.Event()
        begin_shutdown = asyncio.Event()
        never = asyncio.Event()

        @asynccontextmanager
        async def waiting_session(database: Database) -> AsyncIterator[AsyncSession]:
            async with original_session(database) as session:
                recovery_started.set()
                try:
                    await never.wait()
                except asyncio.CancelledError:
                    recovery_cleaning.set()
                    await never.wait()
                    raise
                yield session

        monkeypatch.setattr(Database, "request_session", waiting_session)

        async def run_lifespan() -> None:
            async with application.router.lifespan_context(application):
                await recovery_started.wait()
                lifespan_started.set()
                await begin_shutdown.wait()

        owner = asyncio.create_task(run_lifespan())
        try:
            async with asyncio.timeout(5):
                await lifespan_started.wait()
                begin_shutdown.set()
                await recovery_cleaning.wait()
                owner.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await owner
        finally:
            if not owner.done():
                owner.cancel()
            await asyncio.gather(owner, return_exceptions=True)

    anyio.run(scenario)
    assert probe.closed
    assert not application.state.lifecycle.snapshot().ready


def test_lifecycle_stopping_transition_rejects_healthy_dependency_readiness() -> None:
    """Healthy dependency reports stay draining while lifecycle is stopping."""
    lifecycle = LifecycleState()
    lifecycle.mark_running()
    lifecycle.mark_stopping()

    lifecycle.report_database(reachable=True)

    snapshot = lifecycle.snapshot()
    assert snapshot.status is LifecycleStatus.STOPPING
    assert snapshot.database_status is DatabaseHealthStatus.DRAINING
    assert snapshot.ready is False
