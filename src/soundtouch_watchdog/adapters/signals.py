"""Stop ``serve`` on SIGTERM or SIGINT without taking a lock inside the signal handler.

A Python signal handler runs in the main thread between two bytecodes of whatever it interrupted.
``threading.Event.set`` takes the event's own lock, which the main thread may be holding at that
very moment (inside ``Event.wait``), so setting an event from a handler can deadlock the process
that was asked to stop. :class:`SignalStop` needs no lock: the handler sets a flag and writes one
byte to a socket pair, and the loop's wait is a ``select`` on the other end, which that byte wakes
at once.
"""

from __future__ import annotations

import contextlib
import select
import signal
import socket
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator
    from types import FrameType, TracebackType

__all__ = ["STOP_SIGNALS", "SignalStop", "stopped_by_signals"]

#: SIGTERM is what systemd and docker stop with; SIGINT is Ctrl-C in a terminal.
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)


class SignalStop:
    """The serve loop's stop signal, safe to set from a signal handler.

    Use it as a context manager: the socket pair is closed on exit.
    """

    def __init__(self) -> None:
        """Open the socket pair; unset."""
        self._stopped = False
        self._reader, self._writer = socket.socketpair()
        # A timeout of 0 is non-blocking: the handler's send and the drain never wait.
        self._reader.settimeout(0.0)
        self._writer.settimeout(0.0)

    def __enter__(self) -> SignalStop:
        """This signal."""
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        """Close the socket pair."""
        self._reader.close()
        self._writer.close()

    def is_set(self) -> bool:
        """A stop was asked for."""
        return self._stopped

    def set(self) -> None:
        """Ask for a stop: a flag and one byte, no lock (safe inside a signal handler)."""
        self._stopped = True
        # A full buffer already holds a byte that wakes the wait; a closed pair has no waiter.
        with contextlib.suppress(OSError):
            self._writer.send(b"\0")

    def wait(self, timeout: float | None = None) -> bool:
        """Wait up to ``timeout`` seconds (``None``: until asked) for a stop; ``True`` once asked."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self._stopped:
            # The byte ``set`` writes wakes the select at once; no poll is needed to see the flag.
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                break
            ready, _, _ = select.select([self._reader], [], [], left)
            if ready:
                self._drain()
        return self._stopped

    def _drain(self) -> None:
        with contextlib.suppress(BlockingIOError):
            while self._reader.recv(64):
                pass


@contextmanager
def stopped_by_signals(stop: SignalStop) -> Generator[None]:
    """Let SIGTERM and SIGINT set ``stop`` for the block, and put the previous handlers back after it.

    Only the main thread may install a handler; elsewhere (an embedding host) nothing is
    installed and the loop still stops through ``stop``.

    Args:
        stop: The signal the handlers set.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def request_stop(_signum: int, _frame: FrameType | None) -> None:
        # Nothing that takes a lock the interrupted code may hold (no logging): the running pass
        # finishes, records its delivery and lets go of the state lock.
        stop.set()

    previous = {signum: signal.signal(signum, request_stop) for signum in STOP_SIGNALS}
    try:
        yield
    finally:
        for signum, handler in previous.items():
            # None: a handler not installed from Python; the default is the closest to it.
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)
