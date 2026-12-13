"""Resolve synchronous or asynchronous dependency providers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable


async def resolve_provider[ServiceT](
    factory: Callable[[], ServiceT | Awaitable[ServiceT]],
) -> ServiceT:
    """Resolve one synchronous or asynchronous dependency provider.

    Args:
        factory: Provider callable returning a service instance or awaitable.

    Returns:
        Resolved service instance.
    """
    candidate = factory()
    if isinstance(candidate, Awaitable):
        return await candidate
    return candidate
