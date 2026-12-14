"""A deadline bounds the socket itself: connecting, sending and waiting for response headers.

A mock transport never reaches the socket, so these tests run a real server on 127.0.0.1 that
trickles its response HEADERS one byte at a time, each byte well inside httpx's per-read timeout.
Checks made on the body cannot see that phase at all. The server gives up after a fixed number of
bytes, so a missing deadline fails on the elapsed time instead of hanging the suite.
"""

from __future__ import annotations

import inspect
import socket
import threading
import time
from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.config.watchdog import Timeouts, WatchdogSettings
from soundtouch_watchdog.adapters.deadline_transport import DeadlineTransport, connect_host
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.domain.errors import ServiceUnavailableError
from soundtouch_watchdog.domain.readings import DeviceRef, StreamVerdict

if TYPE_CHECKING:
    from collections.abc import Iterator

#: Seconds between header bytes, and how many the server sends before giving up: 6 s in all,
#: far past every budget below and far inside every per-read timeout.
BYTE_GAP_S = 0.05
MAX_BYTES = 120
BUDGET_S = 0.5
#: Budget plus generous slack for a slow CI host; without the deadline a read takes ~6 s.
BOUND_S = 2.5


@pytest.fixture
def trickling_server() -> Iterator[int]:
    """A server whose every response trickles its status line and headers; yields its port."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(0.2)
    stop = threading.Event()

    def trickle(conn: socket.socket) -> None:
        with conn:
            conn.recv(65536)
            for byte in (b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * MAX_BYTES)[:MAX_BYTES]:
                if stop.is_set():
                    return
                try:
                    conn.sendall(bytes([byte]))
                except OSError:
                    return
                time.sleep(BYTE_GAP_S)

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=trickle, args=(conn,), daemon=True).start()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=2)


def test_a_speaker_trickling_its_headers_is_stopped_at_its_budget(trickling_server: int) -> None:
    client = httpx2.Client(transport=DeadlineTransport(), timeout=2.0)
    reader = HttpSpeakerReader(client, port=trickling_server, budget_s=BUDGET_S)
    started = time.monotonic()
    reading = reader.read(DeviceRef("127.0.0.1", "F0F000000001", "Speaker 1"))
    elapsed = time.monotonic() - started
    assert not reading.reachable
    assert elapsed < BOUND_S, f"read took {elapsed:.1f} s against a {BUDGET_S} s budget"


def test_a_silent_peer_is_given_up_on_at_the_deadline_not_at_the_read_timeout() -> None:
    # A trickling peer is stopped by the refusal once the deadline passed (its next read raises);
    # a SILENT one is only stopped by narrowing the read that is already waiting. With a 5 s read
    # timeout and nothing narrowed, this read would end at 5 s.
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    stop = threading.Event()

    def accept_and_say_nothing() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            stop.wait(timeout=10)

    thread = threading.Thread(target=accept_and_say_nothing, daemon=True)
    thread.start()
    try:
        client = httpx2.Client(transport=DeadlineTransport(), timeout=5.0)
        reader = HttpSpeakerReader(client, port=port, budget_s=BUDGET_S)
        started = time.monotonic()
        reading = reader.read(DeviceRef("127.0.0.1", "F0F000000001", "Speaker 1"))
        elapsed = time.monotonic() - started
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=2)
    assert not reading.reachable
    assert elapsed < BOUND_S, f"read took {elapsed:.1f} s against a {BUDGET_S} s budget"


def test_the_production_wiring_bounds_a_stream_trickling_its_headers(trickling_server: int) -> None:
    settings = WatchdogSettings(timeouts=Timeouts(stream_s=2.0, stream_budget_s=BUDGET_S))
    started = time.monotonic()
    with site_opener()(settings) as site:
        probe = site.prober.probe(f"http://127.0.0.1:{trickling_server}/live")
    elapsed = time.monotonic() - started
    assert probe.verdict is StreamVerdict.DEAD
    assert elapsed < BOUND_S, f"probe took {elapsed:.1f} s against a {BUDGET_S} s budget"


def test_the_production_wiring_bounds_a_service_trickling_its_headers(trickling_server: int) -> None:
    settings = WatchdogSettings(
        service_url=f"http://127.0.0.1:{trickling_server}",
        timeouts=Timeouts(service_s=2.0, service_call_budget_s=BUDGET_S),
    )
    started = time.monotonic()
    with site_opener()(settings) as site, pytest.raises(ServiceUnavailableError):
        site.service.liveness()
    elapsed = time.monotonic() - started
    assert elapsed < BOUND_S, f"call took {elapsed:.1f} s against a {BUDGET_S} s budget"


def test_a_request_outside_any_deadline_goes_through_like_httpx_s_own() -> None:
    # The transport only narrows timeouts inside a deadline; a plain request through it behaves
    # like httpx's own transport. That httpx's timeouts still reach the socket is the next test.
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def answer() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    try:
        with httpx2.Client(transport=DeadlineTransport(), timeout=2.0) as client:
            assert client.get(f"http://127.0.0.1:{port}/").content == b"ok"
    finally:
        listener.close()
        thread.join(timeout=2)


#: One ``socket.getaddrinfo`` entry: family, type, protocol, canonical name, socket address.
_AddrInfo = tuple[
    socket.AddressFamily, socket.SocketKind, int, str, tuple[str, int] | tuple[str, int, int, int] | tuple[int, bytes]
]


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port on 127.0.0.1 whose listener never accepts and whose queue is full.

    Linux drops a SYN that finds the accept queue full, so a connect to it waits out its whole
    timeout: a dead address, without depending on the network the suite runs on.
    """
    listener = socket.create_server(("127.0.0.1", 0), backlog=0)
    port = listener.getsockname()[1]
    fillers: list[socket.socket] = []
    try:
        for _ in range(8):
            filler = socket.socket()
            filler.settimeout(0.3)
            try:
                filler.connect(("127.0.0.1", port))
            except TimeoutError:
                filler.close()
                yield port
                return
            fillers.append(filler)
        pytest.skip("this platform answers a full accept queue, so no connect hangs to bound")
    finally:
        for filler in fillers:
            filler.close()
        listener.close()


def test_a_station_resolving_to_many_dead_addresses_is_stopped_at_its_budget(
    monkeypatch: pytest.MonkeyPatch, silent_port: int
) -> None:
    # The station's owner decides through DNS how many addresses a name has. Each one tried with
    # the timeout computed once for the whole connect would multiply the budget by that count.
    real_getaddrinfo = socket.getaddrinfo

    def four_dead_addresses(
        host: bytes | str | None, port: bytes | str | int | None, *args: int, **kwargs: int
    ) -> list[_AddrInfo]:
        if host != "station.example":
            return real_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", silent_port))] * 4

    monkeypatch.setattr(socket, "getaddrinfo", four_dead_addresses)
    settings = WatchdogSettings(timeouts=Timeouts(stream_s=10.0, stream_budget_s=BUDGET_S))
    started = time.monotonic()
    with site_opener()(settings) as site:
        probe = site.prober.probe(f"http://station.example:{silent_port}/live")
    elapsed = time.monotonic() - started
    assert probe.verdict is StreamVerdict.DEAD
    assert elapsed < BUDGET_S * 2, f"probe took {elapsed:.1f} s against a {BUDGET_S} s budget"


def test_a_host_name_no_resolver_can_encode_is_a_dead_station_not_a_crash() -> None:
    # A DNS label is at most 63 characters; encoding a longer one for the resolver raises a
    # UnicodeError, not an OSError. One hostile preset must not abort a whole --stations pass.
    settings = WatchdogSettings(timeouts=Timeouts(stream_s=2.0, stream_budget_s=BUDGET_S))
    with site_opener()(settings) as site:
        probe = site.prober.probe(f"http://{'a' * 64}.example/live")
    assert probe.verdict is StreamVerdict.DEAD


@pytest.mark.parametrize(
    ("sockaddr", "host"),
    [
        (("192.0.2.1", 80), "192.0.2.1"),
        (("2001:db8::1", 80, 0, 0), "2001:db8::1"),
        (("fe80::1", 80, 0, 2), "fe80::1%2"),
    ],
    ids=["ipv4", "ipv6", "ipv6-link-local"],
)
def test_an_address_keeps_the_zone_a_link_local_one_needs(
    sockaddr: tuple[str, int] | tuple[str, int, int, int], host: str
) -> None:
    # A link-local address means nothing without the interface it was resolved on.
    assert connect_host(sockaddr) == host


def test_the_pool_is_limited_as_httpx_s_own_transport_would_be() -> None:
    # httpx2.Limits() with no arguments is UNLIMITED; httpx's transport defaults to 100/20.
    httpx_default = inspect.signature(httpx2.HTTPTransport).parameters["limits"].default
    assert httpx_default == DeadlineTransport.LIMITS


def test_a_silent_peer_outside_any_deadline_is_given_up_on_at_httpx_s_read_timeout() -> None:
    # Outside a deadline nothing is narrowed, but httpx's own timeout must still reach the socket:
    # dropping it would leave this read waiting until the peer closes, 5 s later.
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    stop = threading.Event()

    def accept_and_say_nothing() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            stop.wait(timeout=5)

    thread = threading.Thread(target=accept_and_say_nothing, daemon=True)
    thread.start()
    try:
        with httpx2.Client(transport=DeadlineTransport(), timeout=1.0) as client:
            started = time.monotonic()
            with pytest.raises(httpx2.ReadTimeout):
                client.get(f"http://127.0.0.1:{port}/")
            elapsed = time.monotonic() - started
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=2)
    assert 0.8 < elapsed < 2.0, f"read ended after {elapsed:.1f} s against a 1 s read timeout"
