"""Middleware for JSON request logging."""

from __future__ import annotations

import logging
import time
from types import FunctionType, MethodType
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.middleware.base import RequestResponseEndpoint

from app.shared.serialization.orjson_codec import dumps_json

_HEALTHCHECK_PATHS = frozenset({"/health/live", "/health/ready"})


def install_request_logging_middleware(
    app: FastAPI,
    logger: logging.Logger,
) -> None:
    """Register JSON request logging middleware on the application."""

    @app.middleware("http")
    async def json_request_logging_middleware(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """Log request success or failure as JSON."""
        start = time.perf_counter()
        headers = request.headers
        request_id = (
            headers.get("x-request-id")
            or headers.get("x-correlation-id")
            or str(uuid4())
        )
        trace_id = headers.get("x-trace-id") or str(uuid4())
        request.state.request_id = request_id
        request.state.trace_id = trace_id
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "request failed",
                extra=_log_extra(request, 500, start, event="request_failed"),
            )
            response = Response(
                content=dumps_json(
                    {"detail": "Internal Server Error", "request_id": request_id}
                ),
                status_code=500,
                media_type="application/json",
            )
        else:
            level = request_log_level(request.url.path, response.status_code)
            if level is not None:
                failed = response.status_code >= 500
                logger.log(
                    level,
                    "request completed with server error"
                    if failed
                    else "request completed",
                    extra=_log_extra(
                        request,
                        response.status_code,
                        start,
                        event="request_server_error" if failed else "request_completed",
                    ),
                )
        response.headers["x-request-id"] = request_id
        response.headers["x-trace-id"] = trace_id
        return response


def request_log_level(path: str, status_code: int) -> int | None:
    """Return the log level of one response, or None for a passing health check."""
    if status_code >= 500:
        return logging.ERROR
    if status_code >= 400:
        return logging.INFO
    return None if path in _HEALTHCHECK_PATHS else logging.DEBUG


def _log_extra(
    request: Request, status_code: int, start: float, event: str
) -> dict[str, str | int | float | None]:
    endpoint = request.scope.get("endpoint")
    return {
        "event": event,
        "request_id": request.state.request_id,
        "correlation_id": request.state.request_id,
        "trace_id": request.state.trace_id,
        "http_method": request.method,
        "path": request.url.path,
        "status_code": status_code,
        "duration_ms": round((time.perf_counter() - start) * 1000, 2),
        "func": (
            f"{endpoint.__module__}.{endpoint.__qualname__}"
            if isinstance(endpoint, FunctionType | MethodType)
            else None
        ),
    }
