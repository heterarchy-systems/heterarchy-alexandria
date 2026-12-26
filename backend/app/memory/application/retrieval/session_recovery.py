"""Best-effort rollback recovery for failed request-scoped database sessions."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

type SessionRollback = Callable[[], Awaitable[None]]


async def safe_session_rollback(rollback: SessionRollback) -> None:
    """Roll back an active session after a recoverable SQL or stage failure."""
    try:
        await rollback()
    except asyncio.CancelledError:
        raise
    except Exception:
        return
