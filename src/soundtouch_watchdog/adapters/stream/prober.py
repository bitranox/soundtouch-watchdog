"""Probe a stream URL: fetch its first bytes, classify them, follow a playlist one level."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

import httpx2

from soundtouch_watchdog.adapters.deadline_transport import bounded_by
from soundtouch_watchdog.adapters.http_body import UNENCODED, BodyRefusedError, Deadline, raw_chunks
from soundtouch_watchdog.domain.readings import StreamProbe, StreamVerdict
from soundtouch_watchdog.domain.streams import classify_stream, playlist_targets

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["HttpStreamProber"]

# Some servers answer only a player-like request, and asking for ICY metadata is what the
# speaker's own player does; a bare client can be refused where the speaker is not.
_HEADERS = {"User-Agent": "SoundTouch", "Icy-MetaData": "1", **UNENCODED}

_DEAD = StreamProbe(StreamVerdict.DEAD, None, "")


class HttpStreamProber:
    """Reads at most ``max_bytes`` of a stream within ``budget_s`` seconds, then closes it.

    One budget covers the whole probe: every redirect, the URL itself, and the first entry of a
    playlist it answers with. Redirects are followed here rather than by httpx, which would read
    each 3xx body whole with no deadline and no size cap; here a 3xx body is never read.
    """

    def __init__(
        self,
        client: httpx2.Client,
        *,
        max_bytes: int,
        max_redirects: int,
        budget_s: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep the client (its timeout bounds each read) and the per-probe limits.

        ``max_redirects`` is how many redirects one fetch follows (``timeouts.stream_max_redirects``).
        """
        self._client = client
        self._max_bytes = max_bytes
        self._max_redirects = max_redirects
        self._budget_s = budget_s
        self._monotonic = clock

    def probe(self, url: str) -> StreamProbe:
        """Probe one URL, following a playlist exactly one level (never walk the open web)."""
        deadline = Deadline.after(self._budget_s, clock=self._monotonic)
        first, head = self._fetch(url, deadline)
        if first.verdict is not StreamVerdict.PLAYLIST:
            return first
        targets = playlist_targets(head)
        if not targets:
            return first
        inner, _ = self._fetch(targets[0], deadline)
        return replace(inner, resolved_to=targets[0])

    def _fetch(self, url: str, deadline: Deadline) -> tuple[StreamProbe, str]:
        for _ in range(self._max_redirects + 1):
            if not url.startswith(("http://", "https://")) or deadline.expired():
                return _DEAD, ""
            try:
                with bounded_by(deadline), self._client.stream("GET", url, headers=_HEADERS) as response:
                    if response.has_redirect_location:
                        url = str(response.url.join(response.headers["location"]))
                        continue
                    head = self._read_head(response, deadline)
                    ctype = response.headers.get("content-type", "")
                    return StreamProbe(
                        classify_stream(response.status_code, ctype, head), response.status_code, ctype
                    ), head
            except httpx2.HTTPError, httpx2.InvalidURL:
                # httpx2.InvalidURL is NOT a subclass of HTTPError: a decoded preset location (or
                # a playlist line, or a Location header) can carry a control character, which
                # httpx2 refuses at request-build time rather than over the network. Treated the
                # same as any other dead stream, so one hostile preset does not abort a whole
                # --stations pass.
                return _DEAD, ""
            except BodyRefusedError:
                # An encoded answer to a request for an unencoded one: nothing it holds is read.
                return _DEAD, ""
        return _DEAD, ""

    def _read_head(self, response: httpx2.Response, deadline: Deadline) -> str:
        # The budget ends the read without an error: what arrived by then is enough to classify
        # (a live stream that trickles is still a stream). Raw bytes, for the reason read_capped
        # gives: a decoded walk never sees a stream of empty compressed blocks.
        head = b""
        for chunk in raw_chunks(response):
            head += chunk
            if len(head) >= self._max_bytes or deadline.expired():
                break
        return head[: self._max_bytes].decode("utf-8", "replace")
