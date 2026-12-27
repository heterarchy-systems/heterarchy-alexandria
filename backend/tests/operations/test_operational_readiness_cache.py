"""Operational readiness cache contracts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import anyio

from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.operations.application.readiness.operational_readiness_cache import (
    OperationalReadinessCache,
)
from app.operations.domain.entities.operational_readiness import (
    OperationalDatabaseSnapshot,
    OperationalGraphSnapshot,
    OperationalRagSnapshot,
    OperationalReadinessSnapshot,
    OperationalVaultSnapshot,
)
from app.operations.domain.event_enum.operational_readiness_enums import (
    OperationalReadinessStatus,
)


def test_readiness_cache_coalesces_misses_and_uses_completion_time_for_ttl() -> None:
    now = 50.0
    healthy = RagHealthState.HEALTHY
    snapshot = OperationalReadinessSnapshot(
        OperationalReadinessStatus.READY,
        True,
        datetime.now(UTC),
        0,
        OperationalVaultSnapshot(True, True, "/vault", "Alexandria", True, 0, 0, 0),
        OperationalDatabaseSnapshot(True, "HEALTHY", "head"),
        OperationalRagSnapshot(
            healthy, healthy, healthy, RagStrategy.HYBRID, "test", 1, None
        ),
        (),
        (),
        (),
        OperationalGraphSnapshot("healthy", True, 0, 0, None, None, None),
    )

    def clock() -> float:
        return now

    async def scenario() -> None:
        nonlocal now
        cache = OperationalReadinessCache(ttl_seconds=5.0, clock=clock)
        first_build = asyncio.Event()
        second_attempt = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def build() -> OperationalReadinessSnapshot:
            nonlocal calls
            calls += 1
            if calls == 1:
                first_build.set()
                await release.wait()
            return snapshot

        async def second_request() -> OperationalReadinessSnapshot:
            second_attempt.set()
            return await cache.get_or_build(build)

        first = asyncio.create_task(cache.get_or_build(build))
        try:
            await first_build.wait()
            second = asyncio.create_task(second_request())
            await second_attempt.wait()
            assert calls == 1
            now = 100.0
        finally:
            release.set()

        assert await asyncio.gather(first, second) == [snapshot, snapshot]
        assert calls == 1
        now = 104.9
        assert await cache.get_or_build(build) is snapshot
        assert calls == 1
        now = 105.0
        assert await cache.get_or_build(build) is snapshot
        assert calls == 2

        uncached = OperationalReadinessCache(ttl_seconds=0.0, clock=clock)
        await uncached.get_or_build(build)
        await uncached.get_or_build(build)
        assert calls == 4

    anyio.run(scenario)
