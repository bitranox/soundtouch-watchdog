"""Bound a streamed HTTP response body while it is being read, not after."""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.http_body import (
    BodyRefusedError,
    BodyTooLargeError,
    Deadline,
    raw_chunks,
    read_capped,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

LIMIT = 10_000


def _chunks(sizes: list[int]) -> Iterator[bytes]:
    for size in sizes:
        yield b"x" * size


def test_a_streamed_body_exceeding_the_limit_raises_with_no_content_length() -> None:
    # Five chunks of 3000 bytes each: 15000 > LIMIT, and a generator body carries no
    # Content-Length, so the guard must come from the running total, not the header.
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=_chunks([3000, 3000, 3000, 3000, 3000]))

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    with client.stream("GET", "http://192.0.2.11:8090/info") as response:
        assert response.headers.get("content-length") is None
        with pytest.raises(BodyTooLargeError, match=str(LIMIT)):
            read_capped(response, limit=LIMIT, deadline=Deadline.after(60.0))


def test_a_body_exactly_at_the_limit_is_returned_whole() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=_chunks([LIMIT]))

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    with client.stream("GET", "http://192.0.2.11:8090/info") as response:
        body = read_capped(response, limit=LIMIT, deadline=Deadline.after(60.0))
    assert len(body) == LIMIT


def test_a_small_body_is_returned_unchanged() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"<info/>")

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    with client.stream("GET", "http://192.0.2.11:8090/info") as response:
        body = read_capped(response, limit=LIMIT, deadline=Deadline.after(60.0))
    assert body == b"<info/>"


def test_a_declared_content_length_above_the_limit_is_refused_before_reading() -> None:
    # The declared header exceeds LIMIT while the actual body is tiny: this exercises the
    # early-exit fast path on its own, distinct from the running-total guard above.
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-length": str(LIMIT + 1)}, content=b"tiny")

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    with client.stream("GET", "http://192.0.2.11:8090/info") as response:
        assert response.headers.get("content-length") == str(LIMIT + 1)
        with pytest.raises(BodyTooLargeError, match=str(LIMIT)):
            read_capped(response, limit=LIMIT, deadline=Deadline.after(60.0))


def test_a_unicode_digit_content_length_is_ignored_as_a_hint() -> None:
    # str.isdigit() accepts Unicode digits (the superscript two below) that int() then refuses;
    # the malformed header must be ignored as a hint, not raise, while the real body is read.
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers=[(b"content-length", b"\xc2\xb2")], content=b"ok")

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    with client.stream("GET", "http://192.0.2.11:8090/info") as response:
        assert response.headers.get("content-length") == "\xb2"
        assert read_capped(response, limit=10, deadline=Deadline.after(60.0)) == b"ok"


def test_a_5000_digit_content_length_is_ignored_as_a_hint() -> None:
    # A decimal string of thousands of digits makes int() refuse (integer string conversion
    # limit); the malformed header must be ignored as a hint, not raise.
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers=[(b"content-length", b"9" * 5000)], content=b"ok")

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    with client.stream("GET", "http://192.0.2.11:8090/info") as response:
        assert read_capped(response, limit=10, deadline=Deadline.after(60.0)) == b"ok"


def test_a_real_body_over_the_limit_still_raises_with_a_garbage_content_length() -> None:
    # A garbage header must not be treated as a green light: the running total over the real
    # bytes read is still the guard.
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers=[(b"content-length", b"\xc2\xb2")], content=_chunks([LIMIT + 1]))

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    with (
        client.stream("GET", "http://192.0.2.11:8090/info") as response,
        pytest.raises(BodyTooLargeError, match=str(LIMIT)),
    ):
        read_capped(response, limit=LIMIT, deadline=Deadline.after(60.0))


@pytest.mark.parametrize("already_read", [True, False], ids=["read-whole", "streamed"])
def test_raw_chunks_refuses_an_encoded_body_however_the_transport_hands_it_over(already_read: bool) -> None:
    # An in-memory response is decoded when it is built, a streamed one is not: walking either
    # would give the prober two different answers for the same reply, so both are refused.
    packed = gzip.compress(b"#EXTM3U\n#EXT-X-VERSION:3\n")
    content: bytes | Iterator[bytes] = packed if already_read else iter([packed])
    response = httpx2.Response(200, headers={"content-encoding": "gzip"}, content=content)
    with pytest.raises(BodyRefusedError, match="gzip"):
        list(raw_chunks(response))


@pytest.mark.parametrize("encoding", ["GZIP", "identity, gzip", "deflate", "zstd", "br"])
def test_raw_chunks_refuses_every_coding_a_decoder_could_rewrite(encoding: str) -> None:
    response = httpx2.Response(200, headers={"content-encoding": encoding}, content=iter([b"x"]))
    with pytest.raises(BodyRefusedError):
        list(raw_chunks(response))


@pytest.mark.parametrize("encoding", ["", "none", "identity, identity", "x-custom"])
@pytest.mark.parametrize("already_read", [True, False], ids=["read-whole", "streamed"])
def test_raw_chunks_passes_a_body_no_decoder_touches(encoding: str, already_read: bool) -> None:
    # httpx hands these back byte for byte in both branches, so there is only one meaning to
    # read; refusing them would call a station dead for sending an empty header.
    content: bytes | Iterator[bytes] = b"ICY" if already_read else iter([b"ICY"])
    response = httpx2.Response(200, headers={"content-encoding": encoding}, content=content)
    assert b"".join(raw_chunks(response)) == b"ICY"
