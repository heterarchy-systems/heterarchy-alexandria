"""In-memory cache boundaries for operational readiness and data integrity."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass

from app.operations.domain.entities.operational_data_integrity import (
    OperationalDataIntegritySnapshot,
)
from app.operations.domain.entities.operational_readiness import (
    OperationalReadinessSnapshot,
)


@dataclass(frozen=True, slots=True)
class OperationalDataIntegrityCacheKey:
    """Cache key representing an unchanged vault state and index revision."""

    vault_path: str
    alexandria_root: str
    vault_exists: bool
    alexandria_root_exists: bool
    indexed_notes: int
    stale_notes: int
    error_notes: int
    index_errors_signature: tuple[tuple[str, str | None, str], ...]
    current_source_revision: str


class OperationalDataIntegrityCache:
    """Bounded single-entry in-memory cache for unchanged vault integrity scans."""

    def __init__(self) -> None:
        """Initialize an empty process-scoped data-integrity cache."""
        self._entry: (
            tuple[
                OperationalDataIntegrityCacheKey,
                OperationalDataIntegritySnapshot,
            ]
            | None
        ) = None

    def get(
        self,
        key: OperationalDataIntegrityCacheKey,
    ) -> OperationalDataIntegritySnapshot | None:
        """Return cached data-integrity diagnostics when the vault key matches.

        Args:
            key: Current vault counts, error signature, and source revision.

        Returns:
            Cached snapshot when unchanged, or None on a cache miss.
        """
        entry = self._entry
        if entry is not None and entry[0] == key:
            return entry[1]
        return None

    def set(
        self,
        key: OperationalDataIntegrityCacheKey,
        snapshot: OperationalDataIntegritySnapshot,
    ) -> None:
        """Store the latest complete data-integrity snapshot.

        Args:
            key: Vault state and source revision key for the snapshot.
            snapshot: Completed data-integrity snapshot to retain.
        """
        self._entry = (key, snapshot)


class OperationalReadinessCache(ABC):
    """Fail-open cache contract for short-lived readiness snapshots."""

    @abstractmethod
    async def get(self) -> OperationalReadinessSnapshot | None:
        """Return the cached snapshot.

        Returns:
            Cached snapshot, or None on a miss or expiration.
        """

    @abstractmethod
    async def set(self, snapshot: OperationalReadinessSnapshot) -> None:
        """Store one snapshot for a bounded TTL.

        Args:
            snapshot: Fresh authoritative readiness snapshot.
        """


class InMemoryOperationalReadinessCache(OperationalReadinessCache):
    """Monotonic-clock TTL cache for process-local operational readiness snapshots."""

    def __init__(
        self,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize the bounded in-memory readiness cache.

        Args:
            ttl_seconds: Positive cache lifetime in seconds.
            clock: Monotonic clock function returning elapsed seconds.
        """
        self._ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._entry: tuple[float, OperationalReadinessSnapshot] | None = None

    async def get(self) -> OperationalReadinessSnapshot | None:
        """Return the cached snapshot while within its monotonic TTL window.

        Returns:
            Cached readiness snapshot, or None when absent or expired.
        """
        entry = self._entry
        if entry is None:
            return None
        expires_at, snapshot = entry
        if self._clock() >= expires_at:
            self._entry = None
            return None
        return snapshot

    async def set(self, snapshot: OperationalReadinessSnapshot) -> None:
        """Store a fresh readiness snapshot with a monotonic expiration deadline.

        Args:
            snapshot: Fresh authoritative readiness snapshot.
        """
        if self._ttl_seconds <= 0.0:
            self._entry = None
            return
        self._entry = (self._clock() + self._ttl_seconds, snapshot)

    def clear(self) -> None:
        """Evict any cached operational readiness snapshot immediately."""
        self._entry = None


class NoopOperationalReadinessCache(OperationalReadinessCache):
    """Disabled cache implementation that preserves uncached behavior."""

    async def get(self) -> None:
        """Always report a cache miss.

        Returns:
            None on every call.
        """
        return None

    async def set(self, snapshot: OperationalReadinessSnapshot) -> None:
        """Discard the snapshot while preserving the cache contract.

        Args:
            snapshot: Snapshot intentionally ignored by the disabled cache.
        """
        del snapshot
