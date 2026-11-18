"""Optional shared Redis client and cache lifecycle contracts."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import ClassVar, cast

import anyio
import pytest
from dependency_injector import providers
from redis.asyncio import Redis

import app.shared.infrastructure.redis_client as redis_client_module
from app.container import (
    ApplicationContainer,
    create_maintenance_job_submitter,
    create_operational_readiness_cache,
)
from app.operations.application.readiness.operational_readiness_cache import (
    NoopOperationalReadinessCache,
)
from app.operations.infrastructure.maintenance_queue.mutations import (
    RedisDeadLetterWriter,
)
from app.operations.infrastructure.maintenance_queue.sources import (
    RedisDeadLetterReader,
)
from app.operations.infrastructure.redis_maintenance_job_queue import (
    RedisMaintenanceJobSubmitter,
)
from app.operations.infrastructure.redis_operational_readiness_cache import (
    RedisOperationalReadinessCache,
)
from app.platform.config.redis_config import MaintenanceQueueConfig, RedisConfig
from app.shared.infrastructure.redis_client import (
    create_redis_client,
    initialize_redis_client,
)


class _FakeRedisClient:
    def __init__(self) -> None:
        self.closed = False
        self.close_calls = 0

    async def aclose(self) -> None:
        self.closed = True
        self.close_calls += 1


class _RedisClientBoundaryRecorder(_FakeRedisClient):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, str]] = []

    async def hgetall(self, key: str) -> dict[str, str]:
        self.calls.append(("hgetall", key))
        return {}

    async def xrevrange(
        self,
        name: str,
        *,
        max: str,
        min: str,
        count: int | None,
    ) -> list[tuple[str, dict[str, str]]]:
        del max, min, count
        self.calls.append(("xrevrange", name))
        return []

    async def xlen(self, stream: str) -> int:
        self.calls.append(("xlen", stream))
        return 0

    async def xtrim(
        self,
        name: str,
        *,
        maxlen: int,
        approximate: bool,
    ) -> int:
        del maxlen, approximate
        self.calls.append(("xtrim", name))
        return 0


class _RecordingRedisType:
    client: ClassVar[_FakeRedisClient] = _FakeRedisClient()
    calls: ClassVar[list[tuple[str, bool, float, float, int, int]]] = []

    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        decode_responses: bool,
        socket_connect_timeout: float,
        socket_timeout: float,
        health_check_interval: int,
        max_connections: int,
    ) -> _FakeRedisClient:
        cls.calls.append(
            (
                url,
                decode_responses,
                socket_connect_timeout,
                socket_timeout,
                health_check_interval,
                max_connections,
            )
        )
        return cls.client


def test_create_redis_client_uses_bounded_lazy_connection_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shared client should remain lazy and cap socket and pool resources."""
    _RecordingRedisType.client = _FakeRedisClient()
    _RecordingRedisType.calls = []
    monkeypatch.setattr(redis_client_module, "Redis", _RecordingRedisType)

    client = create_redis_client("redis://cache:6379/0", max_connections=5)

    assert client is _RecordingRedisType.client
    assert _RecordingRedisType.calls == [
        ("redis://cache:6379/0", False, 0.25, 0.75, 30, 5)
    ]


def test_disabled_redis_resource_yields_none() -> None:
    """Redis remains disabled unless a URL is explicitly configured."""

    async def scenario() -> bool:
        config = RedisConfig(_env_file=None, url=None)
        async with initialize_redis_client(config=config) as client:
            return client is None

    assert anyio.run(scenario) is True


def test_configured_redis_resource_closes_shared_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The process resource should close its bounded client during shutdown."""

    async def scenario() -> tuple[bool, bool]:
        client = _FakeRedisClient()
        monkeypatch.setattr(
            redis_client_module,
            "create_redis_client",
            lambda redis_url, max_connections: client,
        )
        config = RedisConfig(
            _env_file=None,
            url="redis://cache:6379/0",
            max_connections=3,
        )
        async with initialize_redis_client(config=config) as opened:
            was_open_inside = opened is client and not client.closed
        return was_open_inside, client.closed

    assert anyio.run(scenario) == (True, True)


def test_readiness_cache_is_noop_without_enabled_shared_client() -> None:
    """Cache wiring should fail open when Redis is disabled or unavailable."""
    disabled = RedisConfig(_env_file=None, url=None)
    configured = RedisConfig(_env_file=None, url="redis://cache:6379/0")

    assert isinstance(
        create_operational_readiness_cache(disabled, None),
        NoopOperationalReadinessCache,
    )
    assert isinstance(
        create_operational_readiness_cache(configured, None),
        NoopOperationalReadinessCache,
    )


def test_readiness_cache_reuses_the_shared_client() -> None:
    """Enabled cache adapters should not allocate an additional Redis pool."""
    config = RedisConfig(
        _env_file=None,
        url="redis://cache:6379/0",
        operational_readiness_ttl_seconds=3,
    )
    client = cast(Redis, _FakeRedisClient())

    cache = create_operational_readiness_cache(config, client)

    assert isinstance(cache, RedisOperationalReadinessCache)


def test_disabled_maintenance_queue_preserves_readiness_cache() -> None:
    """Readiness caching works independently of maintenance delivery."""
    client = cast(Redis, _FakeRedisClient())
    redis_config = RedisConfig(_env_file=None, url="redis://cache:6379/0")
    queue_config = MaintenanceQueueConfig(
        _env_file=None,
        redis_url="redis://cache:6379/0",
        queue_enabled=False,
    )

    assert create_maintenance_job_submitter(client, queue_config) is None
    assert isinstance(
        create_operational_readiness_cache(redis_config, client),
        RedisOperationalReadinessCache,
    )


@pytest.mark.parametrize(
    ("queue_enabled", "client_present", "expected_submitter"),
    [(True, True, True), (False, True, False), (True, False, False)],
    ids=["enabled", "queue-disabled", "client-absent"],
)
def test_root_maintenance_resource_reuses_lazy_redis_client(
    queue_enabled: bool,
    client_present: bool,
    expected_submitter: bool,
) -> None:
    """All queue capabilities lazily share and close the Redis client once."""

    async def scenario() -> tuple[
        list[str], list[tuple[str, str]], int, bool, bool, bool
    ]:
        client = _RedisClientBoundaryRecorder()
        resource_events: list[str] = []

        @asynccontextmanager
        async def shared_redis_resource() -> AsyncGenerator[Redis | None]:
            resource_events.append("open")
            try:
                yield cast(Redis | None, client if client_present else None)
            finally:
                if client_present:
                    await client.aclose()
                resource_events.append("close")

        url = "redis://cache:6379/0" if client_present else None
        container = ApplicationContainer()
        container.redis_config.override(
            providers.Object(RedisConfig(_env_file=None, url=url))
        )
        container.maintenance_queue_config.override(
            providers.Object(
                MaintenanceQueueConfig(_env_file=None).model_copy(
                    update={
                        "redis_url": url,
                        "queue_enabled": queue_enabled,
                        "stream_name": "test:maintenance:stream",
                        "dead_letter_stream_name": "test:maintenance:dead",
                        "status_key_prefix": "test:maintenance:job",
                    }
                )
            )
        )
        container.redis_client.override(providers.Resource(shared_redis_resource))

        assert resource_events == []
        assert client.calls == []
        resolved = await container.maintenance_job_submitter()
        reader = await container.maintenance_dead_letter_reader()
        writer = await container.maintenance_dead_letter_writer()
        assert resource_events == ["open"]
        assert client.calls == []

        if expected_submitter:
            assert isinstance(resolved, RedisMaintenanceJobSubmitter)
            assert isinstance(reader, RedisDeadLetterReader)
            assert isinstance(writer, RedisDeadLetterWriter)
            assert await resolved.get("not-present") is None
            assert await reader.list_dead_letters(1) == ()
            assert await writer.purge_dead_letters() == 0
            assert client.calls == [
                ("hgetall", "test:maintenance:job:not-present"),
                ("xrevrange", "test:maintenance:dead"),
                ("xlen", "test:maintenance:dead"),
                ("xtrim", "test:maintenance:dead"),
            ]
        else:
            assert resolved is None
            assert reader is None
            assert writer is None
            assert client.calls == []

        await container.shutdown_resources()
        return (
            resource_events,
            client.calls,
            client.close_calls,
            resolved is not None,
            reader is not None,
            writer is not None,
        )

    events, calls, close_calls, submitter_created, reader_created, writer_created = (
        anyio.run(scenario)
    )
    assert events == ["open", "close"]
    assert close_calls == (1 if client_present else 0)
    assert submitter_created is expected_submitter
    assert reader_created is expected_submitter
    assert writer_created is expected_submitter
    assert calls == (
        [
            ("hgetall", "test:maintenance:job:not-present"),
            ("xrevrange", "test:maintenance:dead"),
            ("xlen", "test:maintenance:dead"),
            ("xtrim", "test:maintenance:dead"),
        ]
        if expected_submitter
        else []
    )
