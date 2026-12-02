"""Memory and lifecycle contracts for the Redis maintenance worker."""

from __future__ import annotations

import asyncio
import signal
from datetime import UTC, datetime
from types import FrameType
from typing import cast

import anyio
import pytest
from tests.config_test_data import (
    maintenance_configuration as maintenance_configuration,
)

import app.operations.workers.redis_maintenance_worker as worker_module
from app.container import ApplicationContainer
from app.operations.application.maintenance_job_queue import (
    MaintenanceJobDelivery,
    MaintenanceJobNotAdmitted,
    MaintenanceQueueUnavailableError,
)
from app.operations.domain.entities.maintenance_job import MaintenanceJobSnapshot
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.operations.infrastructure.redis_maintenance_job_consumer import (
    RedisMaintenanceJobConsumer,
)
from app.operations.workers.redis_maintenance_worker import (
    maintenance_worker_lifespan,
)
from app.operations.workers.termination_signal import stop_on_termination_signal
from app.platform.config.redis_config import MaintenanceQueueConfig
from app.shared.infrastructure.database import Database

pytestmark = pytest.mark.usefixtures("maintenance_configuration")


class _RecordingWorkerClient:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def aclose(self) -> None:
        self._events.append("redis-close")


@pytest.mark.parametrize(
    ("queue_enabled", "redis_url"),
    [(False, "redis://cache:6379/0"), (True, None)],
)
def test_disabled_embedded_worker_does_not_create_redis_resources(
    queue_enabled: bool,
    redis_url: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disabled processing should not allocate its dedicated Redis pool."""
    config = MaintenanceQueueConfig(_env_file=None).model_copy(
        update={"queue_enabled": queue_enabled, "redis_url": redis_url}
    )
    monkeypatch.setattr(
        worker_module,
        "create_maintenance_worker_client",
        lambda _config: pytest.fail("disabled worker created a Redis client"),
    )

    async def scenario() -> None:
        async with maintenance_worker_lifespan(
            config,
            cast(Database, object()),
            ApplicationContainer(),
        ):
            pass

    anyio.run(scenario)


def test_enabled_embedded_worker_closes_redis_after_consumer_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lifespan shutdown should join consumers before closing their Redis pool."""

    async def scenario() -> list[str]:
        events: list[str] = []
        loop_started = asyncio.Event()
        client = _RecordingWorkerClient(events)

        class RecordingSubmitter:
            def __init__(
                self,
                current_client: object,
                config: MaintenanceQueueConfig,
            ) -> None:
                del current_client, config
                events.append("submitter-created")

        async def wait_for_stop(
            worker_index: int,
            stop_event: asyncio.Event,
            consumer: RedisMaintenanceJobConsumer,
            database: Database,
            current_container: ApplicationContainer,
        ) -> None:
            del worker_index, consumer, database, current_container
            events.append("consumer-started")
            loop_started.set()
            await stop_event.wait()
            events.append("consumer-stopped")

        config = MaintenanceQueueConfig(_env_file=None).model_copy(
            update={
                "queue_enabled": True,
                "redis_url": "redis://cache:6379/0",
                "worker_concurrency": 1,
            }
        )
        monkeypatch.setattr(
            worker_module,
            "create_maintenance_worker_client",
            lambda _config: client,
        )
        monkeypatch.setattr(
            worker_module,
            "RedisMaintenanceJobSubmitter",
            RecordingSubmitter,
        )
        monkeypatch.setattr(
            worker_module,
            "RedisMaintenanceJobConsumer",
            lambda _client, _config, _submitter: object(),
        )
        monkeypatch.setattr(worker_module, "_consumer_loop", wait_for_stop)

        async with maintenance_worker_lifespan(
            config,
            cast(Database, object()),
            ApplicationContainer(),
        ):
            await asyncio.wait_for(loop_started.wait(), timeout=1)
            assert events[-1] == "consumer-started"
        return events

    events = anyio.run(scenario)

    assert events == [
        "submitter-created",
        "consumer-started",
        "consumer-stopped",
        "redis-close",
    ]


def test_embedded_worker_restarts_consumer_after_unexpected_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One crashed consumer loop should restart without ending app lifespan."""

    async def scenario() -> int:
        restart_observed = asyncio.Event()
        client = _RecordingWorkerClient([])
        loop_count = 0

        async def fail_once_then_wait(
            worker_index: int,
            stop_event: asyncio.Event,
            consumer: RedisMaintenanceJobConsumer,
            database: Database,
            container: ApplicationContainer,
        ) -> None:
            nonlocal loop_count
            del worker_index, consumer, database, container
            loop_count += 1
            if loop_count == 1:
                raise RuntimeError("unexpected consumer failure")
            restart_observed.set()
            await stop_event.wait()

        async def skip_restart_backoff(
            stop_event: asyncio.Event,
            seconds: float,
        ) -> None:
            del stop_event, seconds

        config = MaintenanceQueueConfig(_env_file=None).model_copy(
            update={
                "queue_enabled": True,
                "redis_url": "redis://cache:6379/0",
                "worker_concurrency": 1,
            }
        )
        monkeypatch.setattr(
            worker_module,
            "create_maintenance_worker_client",
            lambda _config: client,
        )
        monkeypatch.setattr(
            worker_module,
            "RedisMaintenanceJobSubmitter",
            lambda _client, _config: object(),
        )
        monkeypatch.setattr(
            worker_module,
            "RedisMaintenanceJobConsumer",
            lambda _client, _config, _submitter: object(),
        )
        monkeypatch.setattr(worker_module, "_consumer_loop", fail_once_then_wait)
        monkeypatch.setattr(
            worker_module,
            "_interruptible_sleep",
            skip_restart_backoff,
        )

        async with maintenance_worker_lifespan(
            config,
            cast(Database, object()),
            ApplicationContainer(),
        ):
            await asyncio.wait_for(restart_observed.wait(), timeout=1)
            assert loop_count == 2
        return loop_count

    assert anyio.run(scenario) == 2


def test_worker_embedding_threads_are_loaded_from_dedicated_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker CPU concurrency should not reuse the API embedding-thread setting."""
    monkeypatch.setenv("SERVICE_RAG_MAINTENANCE_EMBEDDING_THREADS", "2")

    config = MaintenanceQueueConfig(_env_file=None)

    assert config.embedding_threads == 2
    container = ApplicationContainer()
    assert container.maintenance_memory.embedding_config().rag_embedding_threads == 2


class _SingleDeliveryConsumer:
    """Return one delivery while worker error handling owns loop termination."""

    def __init__(self, delivery: MaintenanceJobDelivery) -> None:
        self._delivery = delivery

    async def receive(self, consumer_name: str) -> MaintenanceJobDelivery:
        """Return the configured delivery for the current consumer."""
        del consumer_name
        return self._delivery


def _delivery() -> MaintenanceJobDelivery:
    return MaintenanceJobDelivery(
        stream_id="1-0",
        job=MaintenanceJobSnapshot(
            job_id="job-1",
            kind=MaintenanceJobKind.EMBEDDING_REINDEX,
            status=MaintenanceJobStatus.QUEUED,
            requested_by="test",
            source_id="test-source",
            limit=1,
            force=False,
            attempts=0,
            submitted_at=datetime(2026, 8, 20, tzinfo=UTC),
        ),
    )


def test_consumer_loop_stops_while_receive_is_idle() -> None:
    """Shutdown should interrupt a Redis blocking read without waiting for its timeout."""

    async def scenario() -> None:
        stop_event = asyncio.Event()
        receive_started = asyncio.Event()

        class IdleConsumer:
            async def receive(self, consumer_name: str) -> None:
                del consumer_name
                receive_started.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(
            worker_module._consumer_loop(
                0,
                stop_event,
                cast(RedisMaintenanceJobConsumer, IdleConsumer()),
                cast(Database, object()),
                cast(ApplicationContainer, object()),
            )
        )
        await asyncio.wait_for(receive_started.wait(), timeout=1)
        stop_event.set()
        await asyncio.wait_for(task, timeout=1)

    anyio.run(scenario)


def test_termination_signal_stops_intake_and_chains_the_server_handler() -> None:
    """SIGTERM must stop receiving at once without bypassing the server's shutdown."""

    async def scenario() -> tuple[bool, list[int], bool]:
        server_signals: list[int] = []

        def server_handler(signum: int, frame: FrameType | None) -> None:
            del frame
            server_signals.append(signum)

        original = signal.signal(signal.SIGTERM, server_handler)
        stop_event = asyncio.Event()
        try:
            with stop_on_termination_signal(stop_event):
                signal.raise_signal(signal.SIGTERM)
                await asyncio.wait_for(stop_event.wait(), timeout=1)
            restored = signal.getsignal(signal.SIGTERM) is server_handler
        finally:
            signal.signal(signal.SIGTERM, original)
        return stop_event.is_set(), server_signals, restored

    stopped, server_signals, restored = anyio.run(scenario)

    assert stopped
    assert server_signals == [signal.SIGTERM]
    assert restored


def test_consumer_loop_does_not_admit_delivery_received_during_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delivery racing with shutdown should remain pending and unexecuted."""

    async def scenario() -> bool:
        stop_event = asyncio.Event()
        executed = False

        class StoppingConsumer:
            async def receive(self, consumer_name: str) -> MaintenanceJobDelivery:
                del consumer_name
                stop_event.set()
                return _delivery()

        async def record_execution(
            delivery: MaintenanceJobDelivery,
            consumer: RedisMaintenanceJobConsumer,
            consumer_name: str,
            database: Database,
            container: ApplicationContainer,
        ) -> None:
            nonlocal executed
            del delivery, consumer, consumer_name, database, container
            executed = True

        monkeypatch.setattr(worker_module, "_process_delivery", record_execution)
        await worker_module._consumer_loop(
            0,
            stop_event,
            cast(RedisMaintenanceJobConsumer, StoppingConsumer()),
            cast(Database, object()),
            cast(ApplicationContainer, object()),
        )
        return executed

    assert anyio.run(scenario) is False


def test_consumer_loop_drains_admitted_delivery_before_stopping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normal shutdown should let an admitted operation publish its outcome."""

    async def scenario() -> None:
        stop_event = asyncio.Event()
        execution_started = asyncio.Event()
        release_execution = asyncio.Event()

        async def process_delivery(
            delivery: MaintenanceJobDelivery,
            consumer: RedisMaintenanceJobConsumer,
            consumer_name: str,
            database: Database,
            container: ApplicationContainer,
        ) -> None:
            del delivery, consumer, consumer_name, database, container
            execution_started.set()
            await release_execution.wait()

        monkeypatch.setattr(worker_module, "_process_delivery", process_delivery)
        task = asyncio.create_task(
            worker_module._consumer_loop(
                0,
                stop_event,
                cast(RedisMaintenanceJobConsumer, _SingleDeliveryConsumer(_delivery())),
                cast(Database, object()),
                cast(ApplicationContainer, object()),
            )
        )
        await asyncio.wait_for(execution_started.wait(), timeout=1)
        stop_event.set()
        await asyncio.sleep(0)
        assert not task.done()
        release_execution.set()
        await asyncio.wait_for(task, timeout=1)

    anyio.run(scenario)


def test_consumer_loop_retries_after_receive_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient Redis receive failure should not terminate the embedded worker."""

    async def scenario() -> int:
        stop_event = asyncio.Event()

        class RecoveringConsumer:
            def __init__(self) -> None:
                self.receive_count = 0

            async def receive(self, consumer_name: str) -> None:
                del consumer_name
                self.receive_count += 1
                if self.receive_count == 1:
                    raise MaintenanceQueueUnavailableError("Redis unavailable")
                stop_event.set()

        async def skip_backoff(
            current_stop_event: asyncio.Event,
            seconds: float,
        ) -> None:
            del current_stop_event, seconds

        consumer = RecoveringConsumer()
        monkeypatch.setattr(worker_module, "_interruptible_sleep", skip_backoff)
        await worker_module._consumer_loop(
            0,
            stop_event,
            cast(RedisMaintenanceJobConsumer, consumer),
            cast(Database, object()),
            cast(ApplicationContainer, object()),
        )
        return consumer.receive_count

    assert anyio.run(scenario) == 2


def test_consumer_loop_survives_delivery_transition_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Redis transition outage must not escape and terminate the TaskGroup."""

    async def scenario() -> bool:
        stop_event = anyio.Event()
        delivery = MaintenanceJobDelivery(
            stream_id="1-0",
            job=MaintenanceJobSnapshot(
                job_id="job-1",
                kind=MaintenanceJobKind.EMBEDDING_REINDEX,
                status=MaintenanceJobStatus.RUNNING,
                requested_by="test",
                source_id="test-source",
                limit=1,
                force=False,
                attempts=1,
                submitted_at=datetime(2026, 8, 20, tzinfo=UTC),
            ),
        )
        consumer = cast(
            RedisMaintenanceJobConsumer,
            _SingleDeliveryConsumer(delivery),
        )

        async def fail_delivery(
            current_delivery: MaintenanceJobDelivery,
            current_consumer: RedisMaintenanceJobConsumer,
            consumer_name: str,
            database: Database,
            container: ApplicationContainer,
        ) -> None:
            del current_delivery, current_consumer, consumer_name, database, container
            raise MaintenanceQueueUnavailableError("transition unavailable")

        async def stop_after_failure(
            current_stop_event: anyio.Event,
            seconds: float,
        ) -> None:
            del seconds
            current_stop_event.set()

        monkeypatch.setattr(worker_module, "_process_delivery", fail_delivery)
        monkeypatch.setattr(worker_module, "_interruptible_sleep", stop_after_failure)
        await worker_module._consumer_loop(
            0,
            cast(worker_module.asyncio.Event, stop_event),
            consumer,
            cast(Database, object()),
            cast(ApplicationContainer, object()),
        )
        return stop_event.is_set()

    assert anyio.run(scenario) is True


def test_worker_does_not_execute_when_atomic_admission_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reclaim rejection never crosses the effect boundary."""

    async def scenario() -> bool:
        delivery = MaintenanceJobDelivery(
            stream_id="1-0",
            job=MaintenanceJobSnapshot(
                job_id="job-1",
                kind=MaintenanceJobKind.EMBEDDING_REINDEX,
                status=MaintenanceJobStatus.RUNNING,
                requested_by="test",
                source_id="test-source",
                limit=1,
                force=False,
                attempts=1,
                submitted_at=datetime(2026, 8, 20, tzinfo=UTC),
            ),
        )

        class RejectedAdmissionConsumer:
            async def mark_running(
                self,
                current_delivery: MaintenanceJobDelivery,
            ) -> MaintenanceJobNotAdmitted:
                del current_delivery
                return MaintenanceJobNotAdmitted()

        executed = False

        async def execute_job(
            current_delivery: MaintenanceJobDelivery,
            database: Database,
            container: ApplicationContainer,
        ) -> object:
            nonlocal executed
            del current_delivery, database, container
            executed = True
            raise AssertionError("rejected work crossed the effect boundary")

        monkeypatch.setattr(worker_module, "_execute_job", execute_job)
        await worker_module._process_delivery(
            delivery,
            cast(RedisMaintenanceJobConsumer, RejectedAdmissionConsumer()),
            "worker-a",
            cast(Database, object()),
            cast(ApplicationContainer, object()),
        )
        return executed

    assert anyio.run(scenario) is False
