"""Short-lived process-local cache for operational readiness snapshots."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from app.operations.domain.entities.operational_readiness import (
    OperationalReadinessSnapshot,
)


class OperationalReadinessCache:
    """Build and reuse readiness snapshots within a monotonic TTL."""

    def __init__(
        self,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._entry: tuple[float, OperationalReadinessSnapshot] | None = None
        self._lock = asyncio.Lock()

    async def get_or_build(
        self,
        builder: Callable[[], Awaitable[OperationalReadinessSnapshot]],
    ) -> OperationalReadinessSnapshot:
        if self._ttl_seconds <= 0.0:
            return await builder()

        cached = self._cached()
        if cached is not None:
            return cached

        async with self._lock:
            cached = self._cached()
            if cached is not None:
                return cached
            snapshot = await builder()
            self._entry = (self._clock() + self._ttl_seconds, snapshot)
            return snapshot

    def _cached(self) -> OperationalReadinessSnapshot | None:
        entry = self._entry
        if entry is None:
            return None
        expires_at, snapshot = entry
        if self._clock() >= expires_at:
            self._entry = None
            return None
        return snapshot
