"""Embedding dependency health and persisted fingerprint diagnostics."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from time import monotonic
from typing import Final

from sqlalchemy.exc import SQLAlchemyError

from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.application.retrieval.rag_health import build_rag_dependency_health
from app.memory.application.retrieval.recall.recall_request_cache import (
    current_recall_request_cache,
)
from app.memory.domain.entities.context_read_models import (
    ContextEmbeddingSourceStatus,
    RagDependencyHealth,
)
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)

RECALL_HEALTH_CACHE_TTL_SECONDS: Final[float] = 5.0


type _ProbeKey = tuple[bool, str | None]


def _retry_probe(pending: asyncio.Future[RagDependencyHealth | None]) -> None:
    if not pending.done():
        pending.set_result(None)


class RecallHealthTtlCache:
    """Share a probe result, never its request-bound SQLAlchemy session."""

    def __init__(self, ttl_seconds: float = RECALL_HEALTH_CACHE_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._entry: tuple[_ProbeKey, float, RagDependencyHealth] | None = None
        self._pending: dict[
            tuple[asyncio.AbstractEventLoop, _ProbeKey],
            asyncio.Future[RagDependencyHealth | None],
        ] = {}
        self._generation = object()

    def invalidate(self) -> None:
        """Detach in-flight probes. Their owners and waiters retry in the new generation."""
        self._entry = None
        self._generation = object()
        retired, self._pending = self._pending, {}
        for (loop, _), pending in retired.items():
            loop.call_soon_threadsafe(_retry_probe, pending)

    async def get_or_probe(
        self, key: _ProbeKey, probe: Callable[[], Awaitable[RagDependencyHealth]]
    ) -> RagDependencyHealth:
        """Keep SQL on the owner's task and cancellation local to each waiter."""
        request = current_recall_request_cache()
        while True:
            generation = self._generation
            if request is not None and request.recall_health is not None:
                token, cached_key, cached = request.recall_health
                if token is generation and cached_key == key:
                    return cached
            if self._entry is not None:
                cached_key, expires, cached = self._entry
                if cached_key == key and monotonic() < expires:
                    result = cached
                    break
            if self._ttl <= 0:
                result = await probe()
                break
            loop = asyncio.get_running_loop()
            slot = (loop, key)
            if (pending := self._pending.get(slot)) is not None:
                shared = await asyncio.shield(pending)
                if shared is None or generation is not self._generation:
                    continue
                result = shared
                break
            pending = loop.create_future()
            self._pending[slot] = pending
            try:
                result = await probe()
                if generation is not self._generation:
                    continue
                if result.embedding is not RagHealthState.DEGRADED:
                    self._entry = key, monotonic() + self._ttl, result
                pending.set_result(result)
            finally:
                _retry_probe(pending)
                if self._pending.get(slot) is pending:
                    del self._pending[slot]
            break
        if request is not None and generation is self._generation:
            request.recall_health = generation, key, result
        return result


class ContextEmbeddingHealthService:
    """Evaluate embedding dependencies and source fingerprint consistency."""

    def __init__(
        self,
        provider: EmbeddingProvider | None,
        vector_retrieval_enabled: bool,
        search_sources: list[IContextSearchSource],
        health_cache: RecallHealthTtlCache,
    ) -> None:
        """Initialize health dependencies.

        Args:
            health_cache: Shared monotonic TTL cache for `recall_health()`.
        """
        self._provider = provider
        self._vector_retrieval_enabled = vector_retrieval_enabled
        self._search_sources = search_sources
        self._health_cache = health_cache

    def invalidate_cache(self) -> None:
        """Invalidate cached recall health snapshots after embedding updates."""
        self._health_cache.invalidate()

    def health(self) -> RagDependencyHealth:
        """Return current embedding and vector dependency health."""
        return build_rag_dependency_health(
            embedding_provider=self._provider,
            vector_retrieval_enabled=self._vector_retrieval_enabled,
        )

    async def recall_health(self) -> RagDependencyHealth:
        """Return the lightweight dependency health required by one recall request."""
        provider = self._provider
        key = (
            self._vector_retrieval_enabled,
            provider.fingerprint().key() if provider is not None else None,
        )
        return await self._health_cache.get_or_probe(key, self._probe)

    async def _probe(self) -> RagDependencyHealth:
        provider = self._provider
        health = self.health()
        if provider is None or not _requires_embedding_index_probe(
            health=health,
            vector_retrieval_enabled=self._vector_retrieval_enabled,
        ):
            return health
        try:
            index_status = await _embedding_index_status(provider, self._search_sources)
        except SQLAlchemyError as exc:
            return _embedding_index_status_probe_failed_health(health, exc)
        return _health_with_embedding_index_status(health, index_status, ())

    async def health_with_index_status(self) -> RagDependencyHealth:
        """Return dependency health including persisted fingerprint diagnostics."""
        health = self.health()
        provider = self._provider
        if provider is None or not _requires_embedding_index_probe(
            health=health,
            vector_retrieval_enabled=self._vector_retrieval_enabled,
        ):
            return health
        try:
            source_statuses = await _embedding_source_statuses(
                provider=provider,
                sources=self._search_sources,
            )
        except SQLAlchemyError as exc:
            return _embedding_index_status_probe_failed_health(health, exc)
        index_status = (
            RagHealthState.REINDEX_REQUIRED
            if any(
                status.status is RagHealthState.REINDEX_REQUIRED
                for status in source_statuses
            )
            else RagHealthState.HEALTHY
        )
        return _health_with_embedding_index_status(
            health=health,
            index_status=index_status,
            source_statuses=tuple(source_statuses),
        )


def _requires_embedding_index_probe(
    health: RagDependencyHealth,
    vector_retrieval_enabled: bool,
) -> bool:
    return (
        vector_retrieval_enabled
        and health.vector is RagHealthState.HEALTHY
        and health.embedding is RagHealthState.HEALTHY
    )


def _health_with_embedding_index_status(
    health: RagDependencyHealth,
    index_status: RagHealthState,
    source_statuses: tuple[ContextEmbeddingSourceStatus, ...],
) -> RagDependencyHealth:
    """Apply persisted embedding index status to baseline dependency health.

    Args:
        source_statuses: Optional per-source fingerprint diagnostics.
    """
    if index_status is not RagHealthState.REINDEX_REQUIRED:
        return replace(health, source_statuses=source_statuses)
    warning = (
        "Embedding index status is REINDEX_REQUIRED; vector recall is disabled "
        "across configured sources until all source fingerprints match; run "
        "retrieval reindex before vector recall."
    )
    return replace(
        health,
        embedding=RagHealthState.REINDEX_REQUIRED,
        default_strategy=RagStrategy.FTS_ONLY,
        warnings=(*health.warnings, warning),
        source_statuses=source_statuses,
    )


def _embedding_index_status_probe_failed_health(
    health: RagDependencyHealth,
    error: SQLAlchemyError,
) -> RagDependencyHealth:
    warning = (
        "Embedding index status check failed; vector recall is disabled until "
        f"the storage probe succeeds: {error.__class__.__name__}"
    )
    return replace(
        health,
        embedding=RagHealthState.DEGRADED,
        default_strategy=RagStrategy.FTS_ONLY,
        warnings=(*health.warnings, warning),
    )


async def _embedding_source_statuses(
    provider: EmbeddingProvider,
    sources: list[IContextSearchSource],
) -> list[ContextEmbeddingSourceStatus]:
    """Collect per-source embedding fingerprint diagnostics across search sources."""
    fingerprint = provider.fingerprint()
    return [
        await source.embedding_source_status(
            fingerprint_key=fingerprint.key(),
            current_fingerprint=fingerprint.identity_payload(),
        )
        for source in sources
    ]


async def _embedding_index_status(
    provider: EmbeddingProvider,
    sources: list[IContextSearchSource],
) -> RagHealthState:
    """Return the first persisted fingerprint mismatch status across search sources.

    Returns:
        ``REINDEX_REQUIRED`` on the first mismatched source, otherwise ``HEALTHY``.
    """
    fingerprint = provider.fingerprint()
    for source in sources:
        source_status = await source.embedding_index_status(
            fingerprint_key=fingerprint.key(),
        )
        if source_status is RagHealthState.REINDEX_REQUIRED:
            return source_status
    return RagHealthState.HEALTHY
