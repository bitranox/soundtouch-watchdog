"""Hold every socket operation of a request to the read's overall deadline.

httpx's timeouts bound ONE connect, write or read, and restart on every byte. A peer that trickles
its response headers one byte inside the read timeout is therefore never stopped by them, and the
checks :func:`.http_body.read_capped` makes between body chunks cannot help: the headers arrive
before there is a body to walk. The only place a total bound holds is the socket itself.

``DeadlineTransport`` is httpx's own transport over an httpcore connection pool whose network
backend narrows the timeout of every connect, TLS handshake, write and read to what is left of
the deadline in force (``min(configured, remaining)``), and refuses the operation once nothing is
left. The deadline is put in force per request with :func:`bounded_by`, through a context
variable, because pooled connections outlive any one request. Outside ``bounded_by`` nothing is
narrowed.

A name is resolved here, not inside ``socket.create_connection``, because that tries every
address with the one timeout it was handed: a station whose name resolves to N silent addresses
would get N times its budget. Each address is tried with what is left. The lookup itself takes no
timeout and is not interrupted, but the time it takes is off what is left.
"""

from __future__ import annotations

import contextvars
import socket
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, ClassVar

import httpcore2
import httpx2

from soundtouch_watchdog.domain.text import exception_text

if TYPE_CHECKING:
    import ssl
    from collections.abc import Generator, Iterable

    from .http_body import Deadline

__all__ = ["DeadlineTransport", "bounded_by"]

_IN_FORCE: contextvars.ContextVar[Deadline | None] = contextvars.ContextVar("read_deadline", default=None)

#: httpcore's socket option shape, spelled out: the name it exports is private.
_SocketOption = tuple[int, int, int] | tuple[int, int, bytes | bytearray] | tuple[int, int, None, int]


@contextmanager
def bounded_by(deadline: Deadline) -> Generator[None]:
    """Put ``deadline`` in force for every socket operation made inside the block, in this thread."""
    token = _IN_FORCE.set(deadline)
    try:
        yield
    finally:
        _IN_FORCE.reset(token)


def _narrowed(timeout: float | None, spent: type[httpcore2.TimeoutException]) -> float | None:
    deadline = _IN_FORCE.get()
    if deadline is None:
        return timeout
    remaining = deadline.remaining()
    if remaining <= 0:
        raise spent(f"read deadline of {deadline.seconds:g} s passed")
    return remaining if timeout is None else min(timeout, remaining)


def _addresses(host: str, port: int) -> list[str]:
    """Every address ``host`` resolves to, in resolver order, as httpcore would have tried them."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        # httpcore maps any OSError from its own connect to ConnectError. A name no resolver can
        # encode (a label over 63 characters) raises UnicodeError instead; it is the same "cannot
        # reach this host", and must not escape as a crash that ends a whole pass.
        raise httpcore2.ConnectError(exception_text(error)) from error
    return [connect_host(info[4]) for info in infos]


def connect_host(sockaddr: tuple[str, int] | tuple[str, int, int, int] | tuple[int, bytes]) -> str:
    """The host string to connect to for one resolved socket address.

    An IPv6 link-local address means nothing without the interface it was resolved on, so its
    scope id travels with it as a zone (``fe80::1%2``), which the connect resolves back.

    Examples:
        >>> connect_host(("fe80::1", 80, 0, 2))
        'fe80::1%2'
        >>> connect_host(("192.0.2.1", 80))
        '192.0.2.1'
    """
    match sockaddr:
        case (str() as host, _, _, int() as scope_id) if scope_id:
            return f"{host}%{scope_id}"
        case _:
            return str(sockaddr[0])


class _DeadlineStream(httpcore2.NetworkStream):
    """A connection whose every read and write is narrowed to the deadline in force."""

    def __init__(self, inner: httpcore2.NetworkStream) -> None:
        self._inner = inner

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._inner.read(max_bytes, _narrowed(timeout, httpcore2.ReadTimeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._inner.write(buffer, _narrowed(timeout, httpcore2.WriteTimeout))

    def close(self) -> None:
        self._inner.close()

    def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: str | None = None, timeout: float | None = None
    ) -> httpcore2.NetworkStream:
        narrowed = _narrowed(timeout, httpcore2.ConnectTimeout)
        return _DeadlineStream(self._inner.start_tls(ssl_context, server_hostname, narrowed))

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _DeadlineBackend(httpcore2.NetworkBackend):
    """httpcore's sync backend with every connect narrowed, and every stream it opens wrapped."""

    def __init__(self, inner: httpcore2.NetworkBackend) -> None:
        self._inner = inner

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[_SocketOption] | None = None,
    ) -> httpcore2.NetworkStream:
        last_error: httpcore2.ConnectError | httpcore2.ConnectTimeout | None = None
        for address in _addresses(host, port):
            narrowed = _narrowed(timeout, httpcore2.ConnectTimeout)
            try:
                stream = self._inner.connect_tcp(address, port, narrowed, local_address, socket_options)
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout) as error:
                last_error = error
                continue
            return _DeadlineStream(stream)
        raise last_error or httpcore2.ConnectError(f"{host} resolved to no address")

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[_SocketOption] | None = None
    ) -> httpcore2.NetworkStream:
        narrowed = _narrowed(timeout, httpcore2.ConnectTimeout)
        return _DeadlineStream(self._inner.connect_unix_socket(path, narrowed, socket_options))

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class DeadlineTransport(httpx2.HTTPTransport):
    """httpx's transport, with the deadline in force applied to every socket operation.

    Built on ``HTTPTransport`` so request and response mapping and httpx's exception types stay
    httpx's own. ``HTTPTransport`` takes no network backend, so the connection pool it builds is
    replaced by one that has ours; ``_pool`` is the single private name this relies on, and
    ``tests/test_deadline_transport.py`` fails against a real socket if it ever stops being used.
    """

    #: The pool limits ``HTTPTransport`` itself defaults to. ``httpx2.Limits()`` with no
    #: arguments is not that: it leaves connections unlimited.
    LIMITS: ClassVar[httpx2.Limits] = httpx2.Limits(max_connections=100, max_keepalive_connections=20)

    def __init__(self) -> None:
        """Build the transport with httpx's default limits and certificate verification."""
        super().__init__()
        self._pool = httpcore2.ConnectionPool(
            ssl_context=httpx2.create_ssl_context(),
            max_connections=self.LIMITS.max_connections,
            max_keepalive_connections=self.LIMITS.max_keepalive_connections,
            keepalive_expiry=self.LIMITS.keepalive_expiry,
            network_backend=_DeadlineBackend(httpcore2.SyncBackend()),
        )
