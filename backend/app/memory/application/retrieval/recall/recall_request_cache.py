"""Request-scoped cache for query embeddings, health, and validated filters within one cascade."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from app.memory.domain.contracts.context_recall_contracts import (
    ScopeIdentity,
    validated_scope_identity,
)
from app.memory.domain.entities.context_read_models import RagDependencyHealth
from app.memory.domain.event_enum.context_enums import ContextScope

type ScopeIdentityCacheKey = tuple[
    tuple[ContextScope, ...],
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
]


@dataclass(slots=True)
class RecallRequestCache:
    """Mutable per-request cache scoped to one RecallService cascade."""

    query_vectors: dict[tuple[str, str], tuple[float, ...]] = field(
        default_factory=dict
    )
    inflight_query_vectors: dict[tuple[str, str], asyncio.Future[tuple[float, ...]]] = (
        field(default_factory=dict)
    )
    recall_health: RagDependencyHealth | None = None
    scope_identities: dict[ScopeIdentityCacheKey, ScopeIdentity] = field(
        default_factory=dict
    )
    query_variants: dict[str, tuple[str, ...]] = field(default_factory=dict)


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


def cached_scope_identity(
    include_scopes: tuple[ContextScope, ...],
    project: str | None,
    workspace_id: str | None,
    agent_id: str | None,
    user_id: str | None,
    session_id: str | None,
) -> ScopeIdentity:
    """Validate and cache a scope identity once per active recall request scope.

    Args:
        include_scopes: Requested recall scopes.
        project: Optional project identity.
        workspace_id: Optional workspace identity.
        agent_id: Optional agent identity.
        user_id: Optional user identity.
        session_id: Optional session identity.

    Returns:
        Validated immutable scope identity.
    """
    cache = _ACTIVE_RECALL_CACHE.get()
    if cache is None:
        return validated_scope_identity(
            include_scopes=include_scopes,
            project=project,
            workspace_id=workspace_id,
            agent_id=agent_id,
            user_id=user_id,
            session_id=session_id,
        )
    key: ScopeIdentityCacheKey = (
        include_scopes,
        project,
        workspace_id,
        agent_id,
        user_id,
        session_id,
    )
    cached = cache.scope_identities.get(key)
    if cached is not None:
        return cached
    resolved = validated_scope_identity(
        include_scopes=include_scopes,
        project=project,
        workspace_id=workspace_id,
        agent_id=agent_id,
        user_id=user_id,
        session_id=session_id,
    )
    cache.scope_identities[key] = resolved
    return resolved


@contextmanager
def recall_request_cache_scope() -> Iterator[RecallRequestCache]:
    """Activate a request-scoped cache for one recall cascade.

    Reuses the already-active cache when entered re-entrantly within the same
    request so nested retrieval helpers share health, query vector, and filter caches.

    Yields:
        Active request-scoped cache bound to the current async context.
    """
    existing = _ACTIVE_RECALL_CACHE.get()
    if existing is not None:
        yield existing
        return
    cache = RecallRequestCache()
    token = _ACTIVE_RECALL_CACHE.set(cache)
    try:
        yield cache
    finally:
        _ACTIVE_RECALL_CACHE.reset(token)
