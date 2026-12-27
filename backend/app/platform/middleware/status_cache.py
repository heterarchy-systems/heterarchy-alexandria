"""In-memory monotonic TTL response cache for short-lived status endpoints."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import FastAPI
from starlette.datastructures import QueryParams
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.platform.config.maintenance_config import StatusCacheConfig

_GRAPH_STATUS_PATH = "/obsidian/graph/projection/status"
_EMBEDDING_HEALTH_PATH = "/memory/contexts/rag/status"
_STEWARD_READINESS_PATH = "/operations/memory-steward/readiness"
_COMPACT_ROOT_PATH = "/memory/compacts"
_COMPACT_MUTATION_PREFIX = "/memory/compacts/"
_CACHE_HEADER_NAME_LOWER = b"x-alexandria-cache"
_CACHE_HEADER_OUTPUT = b"X-Alexandria-Cache"

# Typical payloads are 0.3-4 KiB. Keep at most 4 MiB of status bodies.
_MAX_ENTRIES = 64
_MAX_BODY_BYTES = 64 * 1024
_MAX_QUERY_BYTES = 4096

type _StatusCacheKey = tuple[str, tuple[tuple[str, str], ...]]

_INVALIDATION_PATHS: dict[str, tuple[str, ...]] = {
    "/obsidian/graph/projection/rebuild": (_GRAPH_STATUS_PATH,),
    "/obsidian/index/rebuild": (
        _GRAPH_STATUS_PATH,
        _EMBEDDING_HEALTH_PATH,
        _STEWARD_READINESS_PATH,
    ),
    "/operations/maintenance/embedding-reindex/jobs": (
        _EMBEDDING_HEALTH_PATH,
        _STEWARD_READINESS_PATH,
    ),
    "/operations/memory-steward/refresh-current-compact": (_STEWARD_READINESS_PATH,),
}


@dataclass(frozen=True, slots=True)
class _CachedStatusEntry:
    """Immutable cached HTTP status response payload and original headers."""

    expires_at: float
    headers: tuple[tuple[bytes, bytes], ...]
    body: bytes


def _cache_key(scope: Scope) -> _StatusCacheKey | None:
    """Match FastAPI's last value for each scalar status parameter."""
    raw = scope["query_string"]
    if len(raw) > _MAX_QUERY_BYTES:
        return None
    return scope["path"], tuple(sorted(QueryParams(raw).items())) if raw else ()


def _resolve_invalidation_targets(method: str, path: str) -> tuple[str, ...] | None:
    """Resolve cached status paths invalidated by a mutating HTTP request.

    Returns:
        Tuple of cached GET paths to evict on success, or None.
    """
    if method in {"GET", "HEAD", "OPTIONS"}:
        return None
    exact_targets = _INVALIDATION_PATHS.get(path)
    if exact_targets is not None:
        return exact_targets
    if method == "POST" and (
        path == _COMPACT_ROOT_PATH or path.startswith(_COMPACT_MUTATION_PREFIX)
    ):
        return (_STEWARD_READINESS_PATH,)
    return None


class InMemoryStatusCacheMiddleware:
    """Pure ASGI TTL cache for graph status, RAG health, and steward readiness."""

    def __init__(
        self,
        app: ASGIApp,
        config: StatusCacheConfig,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app = app
        self._enabled = config.cache_enabled
        self._clock = clock
        self._ttls: dict[str, float] = {
            _GRAPH_STATUS_PATH: float(config.graph_status_ttl_seconds),
            _EMBEDDING_HEALTH_PATH: float(config.embedding_health_ttl_seconds),
            _STEWARD_READINESS_PATH: float(config.operational_readiness_ttl_seconds),
        }
        self._entries: OrderedDict[
            _StatusCacheKey, _CachedStatusEntry | asyncio.Event
        ] = OrderedDict()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve cached GET status responses and invalidate on successful writes."""
        if not self._enabled or scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        path: str = scope["path"]
        method: str = scope["method"]
        if method == "GET" and path in self._ttls:
            await self._handle_cacheable_get(scope=scope, receive=receive, send=send)
            return
        targets = _resolve_invalidation_targets(method=method, path=path)
        if targets is None:
            await self._app(scope, receive, send)
            return
        await self._handle_invalidating_request(
            targets=targets, scope=scope, receive=receive, send=send
        )

    async def _handle_cacheable_get(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        """Serve a cached entry on HIT or capture and decorate a MISS response."""
        cache_key = _cache_key(scope)
        cached = self._entries.get(cache_key) if cache_key is not None else None
        if cache_key is not None and isinstance(cached, asyncio.Event):
            await cached.wait()
            cached = self._entries.get(cache_key)
            # A failed load must not make each waiter queue behind another retry.
            if isinstance(cached, asyncio.Event):
                cache_key = None
        if (
            cache_key is not None
            and isinstance(cached, _CachedStatusEntry)
            and self._clock() < cached.expires_at
        ):
            self._entries.move_to_end(cache_key)
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [*cached.headers, (_CACHE_HEADER_OUTPUT, b"HIT")],
                }
            )
            await send({"type": "http.response.body", "body": cached.body})
            return

        pending = asyncio.Event()
        if cache_key is not None:
            self._entries[cache_key] = pending
            self._entries.move_to_end(cache_key)
            if len(self._entries) > _MAX_ENTRIES:
                _, evicted = self._entries.popitem(last=False)
                if isinstance(evicted, asyncio.Event):
                    evicted.set()
        cacheable = False
        headers: tuple[tuple[bytes, bytes], ...] = ()
        body = bytearray()

        async def send_and_capture(message: Message) -> None:
            """Decorate response headers with MISS and store complete JSON bodies."""
            nonlocal cacheable, headers
            if message["type"] == "http.response.start":
                headers = tuple(
                    (name, value)
                    for name, value in message["headers"]
                    if name.lower() != _CACHE_HEADER_NAME_LOWER
                )
                cacheable = message["status"] == 200 and any(
                    name.lower() == b"content-type"
                    and value.lower().startswith(b"application/json")
                    for name, value in headers
                )
                message = {
                    **message,
                    "headers": [*headers, (_CACHE_HEADER_OUTPUT, b"MISS")],
                }
            elif (
                cacheable
                and cache_key is not None
                and message["type"] == "http.response.body"
            ):
                data = message.get("body", b"")
                if len(body) + len(data) > _MAX_BODY_BYTES:
                    cacheable = False
                elif message.get("more_body", False):
                    body.extend(data)
                elif self._entries.get(cache_key) is pending:
                    # A successful write or eviction detaches this particular reader.
                    self._entries[cache_key] = _CachedStatusEntry(
                        expires_at=self._clock() + self._ttls[cache_key[0]],
                        headers=headers,
                        body=bytes(body) + data if body else bytes(data),
                    )
                    pending.set()
            await send(message)

        try:
            await self._app(scope, receive, send_and_capture)
        finally:
            if cache_key is not None and self._entries.get(cache_key) is pending:
                del self._entries[cache_key]
            pending.set()

    async def _handle_invalidating_request(
        self, targets: tuple[str, ...], scope: Scope, receive: Receive, send: Send
    ) -> None:
        """Evict targeted cache keys before the caller sees a successful write.

        The database session commits before the response starts, so a later GET
        can only read and store the written state.
        """

        async def evict_on_success(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] < 400:
                for key in tuple(self._entries):
                    if key[0] in targets:
                        entry = self._entries.pop(key)
                        if isinstance(entry, asyncio.Event):
                            entry.set()
            await send(message)

        await self._app(scope, receive, evict_on_success)


def install_status_cache_middleware(
    app: FastAPI,
    config: StatusCacheConfig,
) -> None:
    """Install in-memory exact-path short-lived status caching."""
    app.add_middleware(
        InMemoryStatusCacheMiddleware,
        config=config,
    )
