from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from functools import wraps
from typing import Protocol, runtime_checkable

from fastapi import HTTPException

type RouteExceptionStatusValue = int | tuple[int, str]
type RouteExceptionStatusMapping = Mapping[type[Exception], RouteExceptionStatusValue]
# Broad type justified: FastAPI route handlers may return many response shapes.
type RouteHandlerResult = object
# Broad type justified: route decorators wrap many FastAPI handler signatures.
type RouteAsyncHandler = Callable[..., Awaitable[RouteHandlerResult]]
type RouteExceptionDecorator = Callable[[RouteAsyncHandler], RouteAsyncHandler]


@runtime_checkable
# protocol-contract: structural-seam
class RouteExceptionWithDetail(Protocol):
    """Exception that exposes a structured route-safe detail payload."""

    # Broad type justified: FastAPI HTTPException detail accepts multiple JSON-compatible shapes.
    def route_detail(self) -> object:
        """Return content suitable for FastAPI's HTTPException detail.

        Returns:
            Result produced by route_detail.
        """


def router_exception_status(
    mapping: RouteExceptionStatusMapping,
) -> RouteExceptionDecorator:
    """Map route-layer exceptions to HTTP status responses.

    Args:
        mapping: Value supplied to router_exception_status.

    Returns:
        RouteExceptionDecorator: Value produced by router_exception_status.
    """

    def decorator(handler: RouteAsyncHandler) -> RouteAsyncHandler:
        """Execute decorator.

        Args:
            handler: Route handler wrapped by this decorator.

        Returns:
            RouteAsyncHandler result produced by decorator.
        """

        @wraps(handler)
        # Broad type justified: FastAPI route decorators must forward arbitrary handler arguments.
        async def wrapped(*args: object, **kwargs: object) -> RouteHandlerResult:
            """Execute wrapped.

            Args:
                args: Positional arguments forwarded to the wrapped callable.
                kwargs: Keyword arguments forwarded to the wrapped callable.

            Returns:
                RouteHandlerResult result produced by wrapped.
            """
            try:
                return await handler(*args, **kwargs)
            except HTTPException:
                raise
            except Exception as exc:
                for exception_type, target in mapping.items():
                    if isinstance(exc, exception_type):
                        if isinstance(target, tuple):
                            status_code, detail = target
                        else:
                            status_code = target
                            detail = (
                                exc.route_detail()
                                if isinstance(exc, RouteExceptionWithDetail)
                                else str(exc) or exception_type.__name__
                            )
                        raise HTTPException(
                            status_code=status_code, detail=detail
                        ) from exc
                raise

        return wrapped

    return decorator
