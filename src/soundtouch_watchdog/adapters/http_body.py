"""Read a streamed HTTP response body while bounding it, chunk by chunk.

``response.content`` buffers the whole reply before a caller can check its size, so a peer that
answers with an unbounded body (chunked, no Content-Length, or a lying Content-Length) is read to
completion regardless of a limit checked afterwards. ``read_capped`` bounds the read itself: it
walks the raw body and raises as soon as the running total exceeds the limit, never holding more
than one chunk's worth of bytes past it. It is shared by every adapter that reads a device or
service over HTTP.

The same walk checks an overall ``Deadline`` between chunks. httpx's timeout bounds each READ and
restarts on every byte that arrives, so a peer that trickles one byte just inside it could hold a
pass for as long as it liked. The socket-level half of the same deadline, which also covers
connecting and the response headers, is :mod:`.deadline_transport`.

The body must arrive unencoded: every adapter sends ``UNENCODED`` and an encoded answer is refused
unread. Walking DECODED chunks would let a gzip stream of empty flush blocks run on forever
without the loop body ever running, and decoding would let a small body inflate past the limit
inside one chunk.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import httpx2

__all__ = [
    "UNENCODED",
    "BodyDeadlineError",
    "BodyRefusedError",
    "BodyTooLargeError",
    "Deadline",
    "raw_chunks",
    "read_capped",
]

#: The request header every adapter sends: the body must arrive exactly as it is on the wire.
UNENCODED = {"Accept-Encoding": "identity"}

# ``str.isdigit()`` accepts Unicode digits ("\xb2" superscript, etc.) that ``int()`` then
# refuses, and a decimal string of thousands of digits makes ``int()`` refuse too (Python's
# integer string conversion limit). Match ASCII digits only, bounded well above any real
# Content-Length, so a malformed header is ignored as a hint rather than raising past the
# running-total guard below.
_CONTENT_LENGTH = re.compile(r"[0-9]{1,18}")

#: The content codings httpx decodes (br when brotli is installed). Every other token, an empty
#: header or ``none`` included, is handed over byte for byte, so it gives a body one meaning only.
_DECODED_CODINGS = frozenset({"gzip", "deflate", "br", "zstd"})


class BodyRefusedError(ValueError):
    """The response body was refused while it was being read; the subclass says why."""


class BodyTooLargeError(BodyRefusedError):
    """The response body exceeded the configured limit while it was being read."""


class BodyDeadlineError(BodyRefusedError):
    """The response body was still arriving when its overall deadline passed."""


@dataclass(frozen=True)
class Deadline:
    """A point on a monotonic clock after which a read is abandoned.

    ``clock`` is ``time.monotonic`` in production; a test passes a manual clock so a trickling
    peer can be driven without sleeping.

    Examples:
        >>> now = [100.0]
        >>> deadline = Deadline.after(5.0, clock=lambda: now[0])
        >>> deadline.expired()
        False
        >>> now[0] = 105.5
        >>> deadline.expired()
        True
    """

    at: float
    seconds: float
    clock: Callable[[], float] = field(default=time.monotonic, compare=False)

    @classmethod
    def after(cls, seconds: float, *, clock: Callable[[], float] = time.monotonic) -> Deadline:
        """The deadline ``seconds`` from now on ``clock``."""
        return cls(at=clock() + seconds, seconds=seconds, clock=clock)

    def expired(self) -> bool:
        """Whether the clock has passed the deadline."""
        return self.clock() > self.at

    def remaining(self) -> float:
        """Seconds left; zero or less once the deadline has passed."""
        return self.at - self.clock()

    def check(self) -> None:
        """Raise ``BodyDeadlineError`` once the deadline has passed."""
        if self.expired():
            raise BodyDeadlineError(f"read deadline of {self.seconds:g} s passed")


def _refuse_encoded(response: httpx2.Response) -> None:
    codings = [token.strip().lower() for token in response.headers.get("content-encoding", "").split(",")]
    decoded = [coding for coding in codings if coding in _DECODED_CODINGS]
    if decoded:
        raise BodyRefusedError(f"body is {'+'.join(decoded)}-encoded although an unencoded one was asked for")


def raw_chunks(response: httpx2.Response) -> Iterator[bytes]:
    """The body as it comes off the wire, chunk by chunk.

    A transport may hand over a response it has already read whole (httpx's in-memory responses
    are built that way); its body is then one chunk, since there is nothing left to wait for.

    Examples:
        >>> import httpx2
        >>> list(raw_chunks(httpx2.Response(200, content=b"ok")))
        [b'ok']

    Raises:
        BodyRefusedError: When the body is content-encoded, before any of it is handed over. A
            response read whole was DECODED when it was built while a streamed one was not, so
            walking either would give the same reply two meanings.
    """
    _refuse_encoded(response)
    if response.is_stream_consumed:
        yield response.content
        return
    yield from response.iter_raw()


def read_capped(response: httpx2.Response, *, limit: int, deadline: Deadline) -> bytes:
    """Read ``response`` chunk by chunk, refusing a body over ``limit`` bytes or past ``deadline``.

    Args:
        response: A streaming response, as returned by ``Client.stream(...)`` while still inside
            its context manager (before the body has been read).
        limit: The maximum number of bytes to accept.
        deadline: When to abandon the read. Required, so no caller can forget to bound one.

    Returns:
        The complete body, when it is at or under ``limit`` bytes.

    Raises:
        BodyTooLargeError: As soon as the running total of bytes actually read exceeds ``limit``,
            or immediately when a declared Content-Length already exceeds it. The declared
            Content-Length is an early-exit hint only; the running total over the real bytes read
            is what guards against a lying or absent header.
        BodyDeadlineError: When ``deadline`` has passed before the first chunk or after any chunk.
        BodyRefusedError: When the body is content-encoded, before any of it is read.

    Examples:
        >>> import httpx2
        >>> def handle(request: httpx2.Request) -> httpx2.Response:
        ...     return httpx2.Response(200, content=b"ok")
        >>> client = httpx2.Client(transport=httpx2.MockTransport(handle))
        >>> with client.stream("GET", "http://192.0.2.1/x") as response:
        ...     read_capped(response, limit=10, deadline=Deadline.after(5.0))
        b'ok'
    """
    _refuse_encoded(response)
    declared = response.headers.get("content-length")
    if declared is not None and _CONTENT_LENGTH.fullmatch(declared) and int(declared) > limit:
        raise BodyTooLargeError(f"declared content-length {declared} exceeds the limit of {limit} bytes")
    deadline.check()
    chunks: list[bytes] = []
    total = 0
    for chunk in raw_chunks(response):
        deadline.check()
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            raise BodyTooLargeError(f"body exceeded {limit} bytes while streaming")
    return b"".join(chunks)
