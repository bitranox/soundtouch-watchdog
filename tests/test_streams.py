"""Station probe: classify what a stream URL serves, follow one playlist level, bound the read."""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.config.watchdog import Timeouts
from soundtouch_watchdog.adapters.stream.prober import HttpStreamProber
from soundtouch_watchdog.domain.readings import StreamVerdict
from soundtouch_watchdog.domain.streams import classify_stream, playlist_targets

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


LIMITS = Timeouts()


@pytest.mark.parametrize(
    ("status", "ctype", "head", "verdict"),
    [
        (200, "audio/mpeg", "", StreamVerdict.AUDIO),
        (200, "audio/aacp", "", StreamVerdict.AUDIO),
        (200, "application/ogg", "", StreamVerdict.AUDIO),
        (200, "audio/x-mpegurl", "http://a.example/live.mp3\n", StreamVerdict.PLAYLIST),
        (200, "text/plain", "#EXTM3U\nhttp://a.example/live.mp3\n", StreamVerdict.PLAYLIST),
        (200, "text/plain", "[playlist]\nFile1=http://a.example/live.mp3\n", StreamVerdict.PLAYLIST),
        (200, "application/vnd.apple.mpegurl", "#EXTM3U\n#EXT-X-VERSION:3\n", StreamVerdict.HLS),
        (200, "text/html; charset=utf-8", "<html>", StreamVerdict.NOT_AUDIO),
        (404, "audio/mpeg", "", StreamVerdict.DEAD),
        (None, "", "", StreamVerdict.DEAD),
    ],
)
def test_classify_stream(status: int | None, ctype: str, head: str, verdict: StreamVerdict) -> None:
    assert classify_stream(status, ctype, head) is verdict


def test_playlist_targets_reads_m3u_and_pls_in_order_without_duplicates() -> None:
    body = "#EXTM3U\nhttp://a.example/1\n[playlist]\nFile1=http://a.example/2\nfile2=http://a.example/1\nnot-a-url\n"
    assert playlist_targets(body) == ("http://a.example/1", "http://a.example/2")


def _prober(handle: Callable[[httpx2.Request], httpx2.Response], *, max_bytes: int = 4096) -> HttpStreamProber:
    return HttpStreamProber(
        httpx2.Client(transport=httpx2.MockTransport(handle)),
        max_bytes=max_bytes,
        budget_s=LIMITS.stream_budget_s,
        max_redirects=LIMITS.stream_max_redirects,
    )


def test_an_audio_stream_is_playable() -> None:
    probe = _prober(
        lambda r: httpx2.Response(200, headers={"content-type": "audio/mpeg"}, content=b"\xff\xfb" * 100)
    ).probe("https://a.example/live")
    assert probe.verdict is StreamVerdict.AUDIO
    assert probe.status == 200


def test_a_playlist_is_followed_exactly_one_level() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/list.m3u":
            return httpx2.Response(
                200, headers={"content-type": "audio/x-mpegurl"}, content=b"https://a.example/inner.m3u\n"
            )
        return httpx2.Response(200, headers={"content-type": "audio/x-mpegurl"}, content=b"https://a.example/live\n")

    probe = _prober(handle).probe("https://a.example/list.m3u")
    assert probe.verdict is StreamVerdict.PLAYLIST
    assert probe.resolved_to == "https://a.example/inner.m3u"


def test_a_refused_stream_is_dead() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    assert _prober(refuse).probe("https://a.example/live").verdict is StreamVerdict.DEAD


def test_a_non_http_url_is_dead_without_a_request() -> None:
    calls: list[str] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return httpx2.Response(200)

    probe = _prober(record).probe("file:///etc/passwd")
    assert probe.verdict is StreamVerdict.DEAD
    assert calls == []


def test_a_control_character_in_the_url_is_dead_not_an_abort() -> None:
    """httpx2.InvalidURL is NOT a subclass of httpx2.HTTPError.

    A decoded preset location (or a playlist line) can carry a control character, which httpx2
    refuses while building the request rather than over the network; that must read as one dead
    stream, never crash the whole `--stations` pass.
    """
    assert _prober(lambda r: httpx2.Response(200)).probe("http://a.example/\x01bad").verdict is StreamVerdict.DEAD


def test_the_read_stops_at_max_bytes() -> None:
    sent: list[int] = []

    def stream() -> Iterator[bytes]:
        for _ in range(1000):
            sent.append(1)
            yield b"\x00" * 1024

    probe = _prober(
        lambda r: httpx2.Response(200, headers={"content-type": "audio/mpeg"}, content=stream()), max_bytes=4096
    ).probe("https://a.example/live")
    assert probe.verdict is StreamVerdict.AUDIO
    assert len(sent) < 10


@pytest.mark.parametrize("already_read", [True, False], ids=["read-whole", "streamed"])
def test_an_encoded_stream_is_dead_however_the_transport_hands_it_over(already_read: bool) -> None:
    # A station was asked for an unencoded body; a gzip one is refused, never classified.
    packed = gzip.compress(b"#EXTM3U\n#EXT-X-VERSION:3\n")
    headers = {"content-type": "application/vnd.apple.mpegurl", "content-encoding": "gzip"}
    probe = _prober(
        lambda r: httpx2.Response(200, headers=headers, content=packed if already_read else iter([packed]))
    ).probe("https://a.example/live.m3u8")
    assert probe.verdict is StreamVerdict.DEAD
