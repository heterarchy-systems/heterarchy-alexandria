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
_CACHE_HEADER_NAME_LOWER = b"x-alexandria-cache"
_CACHE_HEADER_OUTPUT = b"X-Alexandria-Cache"

_INVALIDATION_PATHS: dict[str, tuple[str, ...]] = {
    "/obsidian/graph/projection/rebuild": (_GRAPH_STATUS_PATH,),
    "/obsidian/index/rebuild": (_GRAPH_STATUS_PATH, _EMBEDDING_HEALTH_PATH),
    "/operations/maintenance/embedding-reindex/jobs": (_EMBEDDING_HEALTH_PATH,),
}


@dataclass(frozen=True, slots=True)
class _CachedStatusEntry:
    """Immutable cached HTTP status response payload and original headers."""

    expires_at: float
    headers: tuple[tuple[bytes, bytes], ...]
    body: bytes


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
    """Pure ASGI TTL cache for graph projection status and RAG embedding health."""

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
        }
        self._entries: dict[str, _CachedStatusEntry] = {}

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
        method = raw_method if isinstance(raw_method, str) else ""

        ttl_seconds = self._ttls.get(path)
        if method == "GET" and ttl_seconds is not None:
            await self._handle_cacheable_get(
                path=path,
                ttl_seconds=ttl_seconds,
                scope=scope,
                receive=receive,
                send=send,
            )
            return

        invalidation_targets = _INVALIDATION_PATHS.get(path)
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
        path: str,
        ttl_seconds: float,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Serve a cached entry on HIT or capture and decorate a MISS response.

        Args:
            path: Matched cacheable request path.
            ttl_seconds: Configured TTL for this endpoint.
            scope: ASGI request scope.
            receive: ASGI receive channel.
            send: ASGI send channel.
        """
        cached = self._entries.get(path)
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
            self._entries.pop(path, None)

        status_code = 500
        captured_headers: tuple[tuple[bytes, bytes], ...] = ()
        body_buffer = bytearray()

        async def send_and_capture(message: Message) -> None:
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
                    self._entries[path] = _CachedStatusEntry(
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
            nonlocal status_code
            if message.get("type") == "http.response.start":
                raw_status = message.get("status")
                if isinstance(raw_status, int):
                    status_code = raw_status
            await send(message)

        await self._app(scope, receive, observe_status)
        if status_code is not None and status_code < 400:
            for target in targets:
                self._entries.pop(target, None)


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
