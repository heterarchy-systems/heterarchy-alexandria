"""Request-scoped cache for query embeddings and recall health within one cascade."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from app.memory.domain.entities.context_read_models import RagDependencyHealth


@dataclass(slots=True)
class RecallRequestCache:
    """Mutable per-request cache scoped to one RecallService cascade."""

    query_vectors: dict[tuple[str, str], tuple[float, ...]] = field(
        default_factory=dict
    )
    recall_health: RagDependencyHealth | None = None


_ACTIVE_RECALL_CACHE: ContextVar[RecallRequestCache | None] = ContextVar(
    "active_recall_request_cache",
    default=None,
)


def current_recall_request_cache() -> RecallRequestCache | None:
    """Return the active request-scoped recall cache, or None outside a scope.

    Returns:
        Active request cache when running inside ``recall_request_cache_scope``.
    """
    return _ACTIVE_RECALL_CACHE.get()


@contextmanager
def recall_request_cache_scope() -> Iterator[RecallRequestCache]:
    """Activate a fresh request-scoped cache for one recall cascade.

    Yields:
        Newly created request-scoped cache bound to the current async context.
    """
    cache = RecallRequestCache()
    token = _ACTIVE_RECALL_CACHE.set(cache)
    try:
        yield cache
    finally:
        _ACTIVE_RECALL_CACHE.reset(token)
