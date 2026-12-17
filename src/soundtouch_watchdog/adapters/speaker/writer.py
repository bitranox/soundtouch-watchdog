"""What the two writers to a speaker's own API share: its address, the deadline over one write, the POST.

A POWER press (:mod:`.key_presser`) and a preset store (:mod:`.preset_storer`) each send XML to
the speaker at the address it answered on, port 8090, bounded by one deadline per write. What an
answer says the speaker can have done is the one rule of :mod:`soundtouch_watchdog.adapters.http_post`.
"""

from __future__ import annotations

import time
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

import httpx2

from soundtouch_watchdog.adapters.deadline_transport import DeadlineTransport
from soundtouch_watchdog.adapters.http_body import UNENCODED, Deadline
from soundtouch_watchdog.adapters.http_post import post_once

from .parse import MAX_BODY_BYTES
from .reader import SPEAKER_PORT

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from soundtouch_watchdog.adapters.http_post import PostAnswer

__all__ = ["SpeakerWriter", "post_xml"]

#: The headers of every write to a speaker: an unencoded answer (``read_capped`` refuses any
#: other) to an XML body.
_XML_HEADERS: Final[Mapping[str, str]] = MappingProxyType({**UNENCODED, "Content-Type": "application/xml"})


class SpeakerWriter:
    """Writes to speakers at their own addresses, each write under one deadline."""

    def __init__(
        self,
        *,
        timeout_s: float,
        budget_s: float,
        port: int = SPEAKER_PORT,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep what bounds each write.

        Args:
            timeout_s: The client's per-read timeout (``timeouts.speaker_s``).
            budget_s: The deadline over one write (``timeouts.speaker_budget_s``); a press's
                covers the press and its release together.
            port: The speakers' API port.
            transport: The HTTP transport; the deadline-bounded one when ``None`` (a test passes
                ``FakeSite.transport()``).
            clock: The monotonic clock the deadline is measured on.
        """
        self._timeout_s = timeout_s
        self._budget_s = budget_s
        self._port = port
        self._transport = transport
        self._monotonic = clock

    @property
    def call_budget_s(self) -> float:
        """The longest one write takes: a store, or a press and its release."""
        return self._budget_s

    def _deadline(self) -> Deadline:
        return Deadline.after(self._budget_s, clock=self._monotonic)

    def _client(self) -> httpx2.Client:
        transport = self._transport if self._transport is not None else DeadlineTransport()
        return httpx2.Client(timeout=self._timeout_s, transport=transport)

    def _url(self, ip: str, path: str) -> httpx2.URL:
        return httpx2.URL(scheme="http", host=ip, port=self._port, path=path)


def post_xml(client: httpx2.Client, url: httpx2.URL, body: bytes, *, deadline: Deadline) -> PostAnswer:
    """POST ``body`` to a speaker once and read its answer under the body cap and ``deadline``.

    Args:
        client: The client of this write.
        url: The speaker's endpoint.
        body: The XML to send.
        deadline: The deadline over the write.

    Returns:
        What the request met (:func:`~soundtouch_watchdog.adapters.http_post.post_once`).
    """
    return post_once(
        lambda: client.stream("POST", url, content=body, headers=_XML_HEADERS), limit=MAX_BODY_BYTES, deadline=deadline
    )
