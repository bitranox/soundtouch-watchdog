"""The Unix socket the answers are given on.

Who may ask is the file's mode: the service's own user (and root), or a group too. The file starts
closed to everybody else and is opened to the group only once it belongs to it.

Each caller gets a thread of its own, at most :attr:`SocketConfig.max_connections` at a time, and one
deadline for the whole of its request and one for the whole of its answer: a caller that sends
nothing, sends slowly or does not read holds its place for that long and holds up nobody else, the
passes least of all. One more caller than that is told so at once.
"""

from __future__ import annotations

import contextlib
import grp
import logging
import os
import socket
import stat
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...domain.text import exception_text
from .protocol import REQUEST_LIMIT, ErrorCode, RefusedError, encoded_refusal

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from .answers import Answers

__all__ = ["SocketConfig", "SocketRefusedError", "StatusSocket"]

_log = logging.getLogger(__name__)

_CHUNK = 64 * 1024
#: Callers the system holds until they are taken. A full queue refuses a caller that has a timeout at
#: once, so this is far above the number answered at a time: one too many is then told that it is.
_WAITING = 64
#: Seconds after a failed accept (no file descriptor left) before the next one.
_ACCEPT_AGAIN_S = 1.0


class SocketRefusedError(Exception):
    """The socket cannot be opened where the settings say; the text says why."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SocketConfig:
    """What the settings say about it.

    Attributes:
        path: The socket file. Its directory must exist.
        group: The group that may ask; empty for none.
        max_connections: Callers answered at a time.
        timeout_s: Seconds for the whole of a request, and again for the whole of an answer.
    """

    path: Path
    group: str
    max_connections: int
    timeout_s: float


class StatusSocket:
    """Answers callers until it is closed.

    Args:
        config: Where, for whom and for how many.
        answers: What answers a line.
    """

    def __init__(self, config: SocketConfig, answers: Answers) -> None:
        """Open nothing yet."""
        self._config = config
        self._answers = answers
        self._places = threading.BoundedSemaphore(config.max_connections)
        self._closing = threading.Event()
        self._listener: socket.socket | None = None
        self._identity: tuple[int, int] | None = None
        self._accepting: threading.Thread | None = None

    def open(self) -> None:
        """Listen, on a thread of its own.

        Raises:
            SocketRefusedError: Something else is at the path, the group is unknown or not ours to
                give, or the system refused.
        """
        gid = _group_id(self._config.group)
        path = self._config.path
        try:
            _clear_stale(path)
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                # Linux makes the file with the mode the socket has, so it is never wider than this.
                os.fchmod(listener.fileno(), stat.S_IRUSR | stat.S_IWUSR)
                listener.bind(str(path))
                self._listener, self._identity = listener, _identity(path)
                if gid is not None:
                    os.chown(path, -1, gid, follow_symlinks=False)
                    path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IWGRP)
                listener.listen(_WAITING)
                accepting = threading.Thread(target=self._accept, args=(listener,), daemon=True, name="api")
                accepting.start()
                self._accepting = accepting
            except BaseException:
                listener.close()
                self._listener = None
                self._remove()
                raise
        except (OSError, RuntimeError) as error:
            reason = error.strerror if isinstance(error, OSError) and error.strerror else exception_text(error)
            refused = SocketRefusedError(f"cannot open {path}: {reason}")
        else:
            return
        raise refused

    def close(self) -> None:
        """Take no more callers and remove the file, if one was opened. An answer under way may still end."""
        self._closing.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            # A close alone leaves the thread waiting in accept.
            with contextlib.suppress(OSError):
                listener.shutdown(socket.SHUT_RDWR)
            listener.close()
        self._remove()
        if self._accepting is not None:
            self._accepting.join(self._config.timeout_s)

    def _remove(self) -> None:
        identity, self._identity = self._identity, None
        with contextlib.suppress(OSError):
            # Not a file another process put there since.
            if identity is not None and _identity(self._config.path) == identity:
                self._config.path.unlink()

    def _accept(self, listener: socket.socket) -> None:
        told = False
        while not self._closing.is_set():
            try:
                caller, _ = listener.accept()
            except OSError as error:
                if self._closing.is_set():
                    return
                if not told:
                    _log.warning("Status socket: cannot take a caller: %s", error.strerror)
                    told = True
                self._closing.wait(_ACCEPT_AGAIN_S)
                continue
            told = False
            self._take(caller)

    def _take(self, caller: socket.socket) -> None:
        if not self._places.acquire(blocking=False):
            _turn_away(caller, now=self._answers.clock.now())
            return
        try:
            threading.Thread(target=self._serve, args=(caller,), daemon=True, name="api-caller").start()
        except RuntimeError:  # no thread to be had
            self._places.release()
            _turn_away(caller, now=self._answers.clock.now())

    def _serve(self, caller: socket.socket) -> None:
        try:
            # A caller that is late, went away or reads nothing ends here.
            with caller, contextlib.suppress(OSError):
                line = _received(caller, _countdown(self._config.timeout_s))
                if line:
                    _send(caller, self._answers.answer(line), _countdown(self._config.timeout_s))
        finally:
            self._places.release()


def _group_id(name: str) -> int | None:
    if not name:
        return None
    try:
        return grp.getgrnam(name).gr_gid
    except KeyError:
        refused = SocketRefusedError(f"there is no group {name!r}")
    raise refused


def _identity(path: Path) -> tuple[int, int]:
    held = path.lstat()
    return held.st_dev, held.st_ino


def _clear_stale(path: Path) -> None:
    """Remove the socket a killed process left; refuse anything else at the path."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(mode):
        raise FileExistsError(0, "something that is not a socket is there")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(0)
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            path.unlink()
            return
        except BlockingIOError:  # its queue is full, so somebody listens
            pass
    raise FileExistsError(0, "another process answers there")


def _countdown(limit_s: float) -> Callable[[], float]:
    """The seconds left of a limit that starts now.

    Raises:
        TimeoutError: By the returned function, when none are.
    """
    end = time.monotonic() + limit_s

    def left() -> float:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    return left


def _received(caller: socket.socket, left: Callable[[], float]) -> bytes:
    """The request's line; what was sent when the caller ends it without one, or one byte too much."""
    held = bytearray()
    while len(held) <= REQUEST_LIMIT:
        caller.settimeout(left())
        piece = caller.recv(REQUEST_LIMIT + 1 - len(held))
        held += piece
        end = held.find(b"\n")
        if end >= 0:
            return bytes(held[: end + 1])
        if not piece:
            break
    return bytes(held)


def _send(caller: socket.socket, line: bytes, left: Callable[[], float]) -> None:
    rest = memoryview(line)
    while rest:
        caller.settimeout(left())
        rest = rest[caller.send(rest[:_CHUNK]) :]


def _turn_away(caller: socket.socket, *, now: int) -> None:
    busy = RefusedError(ErrorCode.BUSY, "too many callers at a time")
    with caller, contextlib.suppress(OSError):
        caller.settimeout(0)
        caller.send(encoded_refusal(busy, now=now))
