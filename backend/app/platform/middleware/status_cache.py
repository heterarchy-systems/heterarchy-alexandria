"""In-memory monotonic TTL response cache for short-lived status endpoints."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.platform.config.maintenance_config import StatusCacheConfig

_GRAPH_STATUS_PATH = "/obsidian/graph/projection/status"
_EMBEDDING_HEALTH_PATH = "/memory/contexts/rag/status"
_STEWARD_READINESS_PATH = "/operations/memory-steward/readiness"
_COMPACT_ROOT_PATH = "/memory/compacts"
_COMPACT_MUTATION_PREFIX = "/memory/compacts/"
_CACHE_HEADER_NAME_LOWER = b"x-alexandria-cache"
_CACHE_HEADER_OUTPUT = b"X-Alexandria-Cache"

type _StatusCacheKey = tuple[str, bytes]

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


def _normalize_query_string(raw_query_string: object) -> bytes:
    """Normalize raw ASGI query-string bytes into canonical parameter order.

    Args:
        raw_query_string: Raw ``query_string`` entry from the ASGI HTTP scope.

    Returns:
        Canonicalized query-string bytes.
    """
    if not isinstance(raw_query_string, bytes) or not raw_query_string:
        return b""
    parts = [part for part in raw_query_string.split(b"&") if part]
    if len(parts) <= 1:
        return parts[0] if parts else b""
    parts.sort()
    return b"&".join(parts)


def _resolve_invalidation_targets(method: str, path: str) -> tuple[str, ...] | None:
    """Resolve cached status paths invalidated by a mutating HTTP request.

    Args:
        method: Uppercase HTTP request method.
        path: Request path from the ASGI scope.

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


def _extract_raw_headers(raw_headers: object) -> list[tuple[bytes, bytes]]:
    """Extract typed ASGI byte header pairs without any existing cache header.

    Args:
        raw_headers: Raw ASGI headers sequence from http.response.start.

    Returns:
        Filtered byte header pairs excluding X-Alexandria-Cache.
    """
    if not isinstance(raw_headers, (list, tuple)):
        return []
    extracted: list[tuple[bytes, bytes]] = []
    for item in raw_headers:
        if (
            isinstance(item, (list, tuple))
            and len(item) == 2
            and isinstance(item[0], bytes)
            and isinstance(item[1], bytes)
        ):
            if item[0].lower() == _CACHE_HEADER_NAME_LOWER:
                continue
            extracted.append((item[0], item[1]))
    return extracted


def _is_json_headers(headers: tuple[tuple[bytes, bytes], ...]) -> bool:
    """Check whether ASGI response headers declare an application/json body.

    Args:
        headers: ASGI byte header pairs.

    Returns:
        True when Content-Type starts with application/json.
    """
    for key, value in headers:
        if key.lower() == b"content-type":
            return value.lower().startswith(b"application/json")
    return False


class InMemoryStatusCacheMiddleware:
    """Pure ASGI TTL cache for graph status, RAG health, and steward readiness."""

    def __init__(
        self,
        app: ASGIApp,
        config: StatusCacheConfig,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize InMemoryStatusCacheMiddleware with bounded TTL policies.

        Args:
            app: Downstream ASGI application.
            config: Validated status cache TTL settings.
            clock: Monotonic clock callable for deterministic TTL checks.
        """
        self._app = app
        self._enabled = config.cache_enabled
        self._clock = clock
        self._ttls: dict[str, float] = {
            _GRAPH_STATUS_PATH: float(config.graph_status_ttl_seconds),
            _EMBEDDING_HEALTH_PATH: float(config.embedding_health_ttl_seconds),
            _STEWARD_READINESS_PATH: float(config.operational_readiness_ttl_seconds),
        }
        self._entries: dict[_StatusCacheKey, _CachedStatusEntry] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve cached GET status responses and invalidate on successful writes.

        Args:
            scope: ASGI connection scope.
            receive: ASGI receive channel.
            send: ASGI send channel.
        """
        if not self._enabled or scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        raw_path = scope.get("path")
        path = raw_path if isinstance(raw_path, str) else ""
        raw_method = scope.get("method")
        method = raw_method.upper() if isinstance(raw_method, str) else ""

        ttl_seconds = self._ttls.get(path)
        if method == "GET" and ttl_seconds is not None:
            cache_key: _StatusCacheKey = (
                path,
                _normalize_query_string(scope.get("query_string", b"")),
            )
            await self._handle_cacheable_get(
                cache_key=cache_key,
                ttl_seconds=ttl_seconds,
                scope=scope,
                receive=receive,
                send=send,
            )
            return

        invalidation_targets = _resolve_invalidation_targets(method=method, path=path)
        if invalidation_targets is not None:
            await self._handle_invalidating_request(
                targets=invalidation_targets,
                scope=scope,
                receive=receive,
                send=send,
            )
            return

        await self._app(scope, receive, send)

    async def _handle_cacheable_get(
        self,
        *,
        cache_key: _StatusCacheKey,
        ttl_seconds: float,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Serve a cached entry on HIT or capture and decorate a MISS response.

        Args:
            cache_key: Normalized ``(path, query_string)`` cache key.
            ttl_seconds: Configured TTL for this endpoint.
            scope: ASGI request scope.
            receive: ASGI receive channel.
            send: ASGI send channel.
        """
        cached = self._entries.get(cache_key)
        if cached is not None:
            if self._clock() < cached.expires_at:
                hit_headers = [*cached.headers, (_CACHE_HEADER_OUTPUT, b"HIT")]
                await send(
                    {
                        "type": "http.response.start",
                        "status": 200,
                        "headers": hit_headers,
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": cached.body,
                        "more_body": False,
                    }
                )
                return
            self._entries.pop(cache_key, None)

        status_code = 500
        captured_headers: tuple[tuple[bytes, bytes], ...] = ()
        body_buffer = bytearray()

        async def send_and_capture(message: Message) -> None:
            """Decorate response headers with MISS and buffer 200 JSON bodies."""
            nonlocal status_code, captured_headers
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                raw_status = message.get("status")
                status_code = raw_status if isinstance(raw_status, int) else 500
                base_headers = _extract_raw_headers(message.get("headers"))
                captured_headers = tuple(base_headers)
                decorated_message: Message = {
                    **message,
                    "headers": [*base_headers, (_CACHE_HEADER_OUTPUT, b"MISS")],
                }
                await send(decorated_message)
                return
            if msg_type == "http.response.body":
                chunk = message.get("body", b"")
                if isinstance(chunk, bytes):
                    body_buffer.extend(chunk)
                more_body = bool(message.get("more_body", False))
                await send(message)
                if (
                    not more_body
                    and status_code == 200
                    and _is_json_headers(captured_headers)
                ):
                    self._entries[cache_key] = _CachedStatusEntry(
                        expires_at=self._clock() + ttl_seconds,
                        headers=captured_headers,
                        body=bytes(body_buffer),
                    )
                return
            await send(message)

        await self._app(scope, receive, send_and_capture)

    async def _handle_invalidating_request(
        self,
        *,
        targets: tuple[str, ...],
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Evict targeted cache keys after a successful write response.

        Args:
            targets: Cached GET paths to evict on status_code < 400.
            scope: ASGI request scope.
            receive: ASGI receive channel.
            send: ASGI send channel.
        """
        status_code: int | None = None

        async def observe_status(message: Message) -> None:
            """Record downstream HTTP status codes before forwarding ASGI messages."""
            nonlocal status_code
            if message.get("type") == "http.response.start":
                raw_status = message.get("status")
                if isinstance(raw_status, int):
                    status_code = raw_status
            await send(message)

        await self._app(scope, receive, observe_status)
        if status_code is not None and status_code < 400:
            target_set = set(targets)
            matching_keys = [
                cache_key for cache_key in self._entries if cache_key[0] in target_set
            ]
            for cache_key in matching_keys:
                self._entries.pop(cache_key, None)


def install_status_cache_middleware(
    app: FastAPI,
    config: StatusCacheConfig,
) -> None:
    """Install in-memory exact-path short-lived status caching.

    Args:
        app: FastAPI application receiving the middleware.
        config: Validated status cache TTL settings.
    """
    app.add_middleware(
        InMemoryStatusCacheMiddleware,
        config=config,
    )
