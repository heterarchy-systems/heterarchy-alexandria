"""Embedding dependency health and persisted fingerprint diagnostics."""

from __future__ import annotations

import time
from dataclasses import replace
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


class RecallHealthTtlCache:
    """Short-lived monotonic TTL cache for lightweight recall health probes."""

    def __init__(
        self,
        ttl_seconds: float = RECALL_HEALTH_CACHE_TTL_SECONDS,
    ) -> None:
        """Initialize an empty monotonic TTL cache.

        Args:
            ttl_seconds: Cache lifetime in monotonic seconds.
        """
        self._ttl_seconds = ttl_seconds
        self._entry: (
            tuple[tuple[bool, str | None], float, RagDependencyHealth] | None
        ) = None

    def get(self, key: tuple[bool, str | None]) -> RagDependencyHealth | None:
        """Return a cached health snapshot when unexpired for the active key.

        Args:
            key: Tuple of `(vector_retrieval_enabled, fingerprint_key)`.

        Returns:
            Cached `RagDependencyHealth` when fresh, otherwise None.
        """
        if self._entry is None:
            return None
        cached_key, expires_at, health = self._entry
        if cached_key != key or time.monotonic() >= expires_at:
            return None
        return health

    def set(
        self,
        key: tuple[bool, str | None],
        health: RagDependencyHealth,
    ) -> None:
        """Store a fresh recall health snapshot for `ttl_seconds` monotonic seconds.

        Args:
            key: Tuple of `(vector_retrieval_enabled, fingerprint_key)`.
            health: Computed recall health snapshot.
        """
        self._entry = (key, time.monotonic() + self._ttl_seconds, health)

    def invalidate(self) -> None:
        """Clear any cached recall health snapshot immediately."""
        self._entry = None


class ContextEmbeddingHealthService:
    """Evaluate embedding dependencies and source fingerprint consistency."""

    def __init__(
        self,
        provider: EmbeddingProvider | None,
        vector_retrieval_enabled: bool,
        search_sources: list[IContextSearchSource],
        health_cache: RecallHealthTtlCache | None = None,
    ) -> None:
        """Initialize health dependencies.

        Args:
            provider: Optional embedding provider.
            vector_retrieval_enabled: Whether vector retrieval is configured.
            search_sources: Configured retrieval and index sources.
            health_cache: Optional shared monotonic TTL cache for `recall_health()`.
        """
        self._provider = provider
        self._vector_retrieval_enabled = vector_retrieval_enabled
        self._search_sources = search_sources
        self._health_cache = (
            health_cache if health_cache is not None else RecallHealthTtlCache()
        )

    def bind_cache(self, health_cache: RecallHealthTtlCache) -> None:
        """Attach a shared monotonic TTL cache instance.

        Args:
            health_cache: Shared monotonic TTL cache.
        """
        self._health_cache = health_cache

    def invalidate_cache(self) -> None:
        """Invalidate cached recall health snapshots after embedding updates."""
        self._health_cache.invalidate()
        cache = current_recall_request_cache()
        if cache is not None:
            cache.recall_health = None

    def health(self) -> RagDependencyHealth:
        """Return current embedding and vector dependency health.

        Returns:
            Health state for FTS, vector, and embedding dependencies.
        """
        return build_rag_dependency_health(
            embedding_provider=self._provider,
            vector_retrieval_enabled=self._vector_retrieval_enabled,
        )

    async def recall_health(self) -> RagDependencyHealth:
        """Return the lightweight dependency health required by one recall request.

        Returns:
            Health state based on the first persisted fingerprint mismatch without
            calculating source-level diagnostic row counts.
        """
        cache = current_recall_request_cache()
        if cache is not None and cache.recall_health is not None:
            return cache.recall_health
        provider = self._provider
        ttl_key = (
            self._vector_retrieval_enabled,
            provider.fingerprint().key() if provider is not None else None,
        )
        ttl_cached = self._health_cache.get(ttl_key)
        if ttl_cached is not None:
            if cache is not None:
                cache.recall_health = ttl_cached
            return ttl_cached
        health = self.health()
        if provider is None or not _requires_embedding_index_probe(
            health=health,
            vector_retrieval_enabled=self._vector_retrieval_enabled,
        ):
            self._health_cache.set(ttl_key, health)
            if cache is not None:
                cache.recall_health = health
            return health
        try:
            index_status = await _embedding_index_status(
                provider=provider,
                sources=self._search_sources,
            )
        except SQLAlchemyError as exc:
            failed = _embedding_index_status_probe_failed_health(health, exc)
            if cache is not None:
                cache.recall_health = failed
            return failed
        result = _health_with_embedding_index_status(
            health=health,
            index_status=index_status,
            source_statuses=(),
        )
        self._health_cache.set(ttl_key, result)
        if cache is not None:
            cache.recall_health = result
        return result

    async def health_with_index_status(self) -> RagDependencyHealth:
        """Return dependency health including persisted fingerprint diagnostics.

        Returns:
            Health state and source-level embedding fingerprint row counts.
        """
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

    async def source_statuses(self) -> list[ContextEmbeddingSourceStatus]:
        """Return source-level embedding fingerprint diagnostics.

        Returns:
            One status object per configured Context retrieval source.
        """
        provider = self._provider
        health = self.health()
        if (
            provider is None
            or not self._vector_retrieval_enabled
            or health.vector is not RagHealthState.HEALTHY
            or health.embedding is not RagHealthState.HEALTHY
        ):
            return []
        return await _embedding_source_statuses(
            provider=provider,
            sources=self._search_sources,
        )


def _requires_embedding_index_probe(
    health: RagDependencyHealth,
    vector_retrieval_enabled: bool,
) -> bool:
    """Execute requires embedding index probe.

    Args:
        vector_retrieval_enabled: Whether vector retrieval is enabled.

    Returns:
        Whether requires embedding index probe.
    """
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
        health: Baseline RAG dependency health snapshot.
        index_status: Persisted embedding index health state.
        source_statuses: Optional per-source fingerprint diagnostics.

    Returns:
        Updated RAG dependency health snapshot.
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
    """Execute embedding index status probe failed health.

    Args:
        error: Error value being processed.
    """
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
    """Collect per-source embedding fingerprint diagnostics across search sources.

    Args:
        provider: Active embedding provider supplying the current fingerprint.
        sources: Configured Context retrieval sources.

    Returns:
        Source-level embedding fingerprint statuses in source order.
    """
    fingerprint = provider.fingerprint()
    return [
        await source.embedding_source_status(
            model_name=provider.model_name,
            dimensions=provider.dimensions,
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

    Args:
        provider: Active embedding provider supplying the current fingerprint.
        sources: Configured Context retrieval sources.

    Returns:
        ``REINDEX_REQUIRED`` on the first mismatched source, otherwise ``HEALTHY``.
    """
    fingerprint = provider.fingerprint()
    for source in sources:
        source_status = await source.embedding_index_status(
            model_name=provider.model_name,
            dimensions=provider.dimensions,
            fingerprint_key=fingerprint.key(),
        )
        if source_status is RagHealthState.REINDEX_REQUIRED:
            return source_status
    return RagHealthState.HEALTHY
