"""Stop maintenance intake as soon as the process is told to terminate."""

from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Generator
from contextlib import contextmanager
from types import FrameType

_TERMINATION_SIGNALS = (signal.SIGINT, signal.SIGTERM)


@contextmanager
def stop_on_termination_signal(stop_event: asyncio.Event) -> Generator[None]:
    """Set `stop_event` on SIGINT/SIGTERM while still running the prior handler.

    ASGI lifespan shutdown only starts after the server has drained its HTTP
    connections, so a worker that waits for it keeps consuming during the whole
    drain. The server's own handler is chained rather than replaced, so its
    shutdown sequence is unchanged.

    Args:
        stop_event: Event that tells the consumers to stop receiving.

    Yields:
        Control while the chained handlers are installed.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    loop = asyncio.get_running_loop()
    previous = {sig: signal.getsignal(sig) for sig in _TERMINATION_SIGNALS}

    def handler(signum: int, frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(stop_event.set)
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
