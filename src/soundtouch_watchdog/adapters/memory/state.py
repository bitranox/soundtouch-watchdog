"""A state store whose lock another process holds: the contention ``accept`` and ``serve`` meet.

Test support that lives in ``src`` by ADR 0001. :class:`HeldElsewhere` wraps a real store and
holds the real lock file through a second ``FileLock``, as another process would, so the wrapped
store sees the lock taken, calls its ``on_wait`` and refuses exactly as it does in production.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from filelock import FileLock

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path
    from types import TracebackType

    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.application.state import StoredState

__all__ = ["HeldElsewhere"]


class HeldElsewhere:
    """A :class:`~soundtouch_watchdog.application.ports.StateStore` whose lock is held elsewhere.

    Use it as a context manager: the other holder lets go on exit. Every attempt at the lock is
    made with no wait, whatever wait the caller asked for, so a guard's one-second slices cost
    nothing: the wrapped store sees the lock held, calls ``on_wait`` and refuses, as it does once
    a slice ran out.

    Args:
        inner: The real store.
        free_on: The attempt (counted from 1) on which the other holder lets go first; ``None``
            holds it for good.
        events: Where "lock held" and "lock released" are appended; a fresh list when ``None``.
        on_attempt: Called with the attempt's number before it is made (to raise a signal, say).
    """

    def __init__(
        self,
        inner: StateStore,
        *,
        free_on: int | None = None,
        events: list[str] | None = None,
        on_attempt: Callable[[int], None] | None = None,
    ) -> None:
        """Take the other holder's lock at once."""
        self._inner = inner
        self._other = FileLock(inner.path.with_name(f"{inner.path.name}.lock"), fallback_to_soft=False)
        self._other.acquire(timeout=0)
        self._free_on = free_on
        self._on_attempt = on_attempt
        self.attempts: list[float | None] = []
        self.events: list[str] = events if events is not None else []

    def __enter__(self) -> HeldElsewhere:
        """This store."""
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        """Let the other holder go, if it still holds the lock."""
        if self._other.is_locked:
            self._other.release()

    @property
    def path(self) -> Path:
        """The wrapped store's state file."""
        return self._inner.path

    @contextmanager
    def lock(self, *, timeout_s: float | None = None, on_wait: Callable[[Path], None] | None = None) -> Generator[None]:
        """Record the attempt and its asked-for wait, then try the real lock without waiting."""
        self.attempts.append(timeout_s)
        if self._on_attempt is not None:
            self._on_attempt(len(self.attempts))
        if len(self.attempts) == self._free_on:
            self._other.release()
        with self._inner.lock(timeout_s=0, on_wait=on_wait):
            self.events.append("lock held")
            yield
        self.events.append("lock released")

    def load(self) -> StoredState:
        """The wrapped store's state."""
        return self._inner.load()

    def save(self, state: StoredState) -> None:
        """Save through the wrapped store."""
        self._inner.save(state)

    def snapshot(self) -> StoredState:
        """The wrapped store's snapshot: a lock-free reader does not meet the held lock at all."""
        return self._inner.snapshot()

    def check_path(self) -> None:
        """The wrapped store's check of its path: it takes no lock either."""
        self._inner.check_path()
