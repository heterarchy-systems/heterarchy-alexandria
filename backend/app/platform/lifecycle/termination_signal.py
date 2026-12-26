"""Start application drain before the HTTP server waits for open connections."""

from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import FrameType

_TERMINATION_SIGNALS = (signal.SIGINT, signal.SIGTERM)


@contextmanager
def stop_on_termination_signal(begin_drain: Callable[[], None]) -> Generator[None]:
    """Begin draining on SIGINT/SIGTERM while still running the prior handler.

    ASGI shutdown begins only after the server drains its connections.
    Chain the server handler and release long-lived subscriptions first.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    loop = asyncio.get_running_loop()
    previous = {sig: signal.getsignal(sig) for sig in _TERMINATION_SIGNALS}

    def handler(signum: int, frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(begin_drain)
        chained = previous[signal.Signals(signum)]
        if callable(chained):
            chained(signum, frame)

    installed = [sig for sig, chained in previous.items() if callable(chained)]
    for sig in installed:
        signal.signal(sig, handler)
    try:
        yield
    finally:
        for sig in installed:
            if signal.getsignal(sig) is handler:
                signal.signal(sig, previous[sig])
