"""Read one speaker over its local HTTP API."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import httpx2

from soundtouch_watchdog.adapters.deadline_transport import bounded_by
from soundtouch_watchdog.adapters.http_body import UNENCODED, BodyRefusedError, Deadline, read_capped
from soundtouch_watchdog.domain.clock_repair import ClockReading
from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerReading
from soundtouch_watchdog.domain.text import describe_exception, exception_text
from soundtouch_watchdog.domain.wifi import excludes

from .parse import (
    MAX_BODY_BYTES,
    SpeakerBodyError,
    parse_clock,
    parse_info,
    parse_network_info,
    parse_now_playing,
    parse_presets,
    parse_radio_ready,
    wedged_by,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from soundtouch_watchdog.domain.readings import SpeakerInfo
    from soundtouch_watchdog.domain.wifi import NetworkInfo

__all__ = ["SPEAKER_PORT", "HttpSpeakerReader", "NetworkSpeakerReader"]

SPEAKER_PORT = 8090
#: What a speaker that did not answer, or answered garbage, raises from a GET and its parse.
#: httpx2.InvalidURL is NOT a subclass of HTTPError; the URL is built from the device's IP
#: (validated at the AfterTouch client boundary), but catching it too means a future untrusted IP
#: still reads as unreachable instead of aborting the whole pass.
_UNANSWERED = (httpx2.HTTPError, httpx2.InvalidURL, SpeakerBodyError)


def _wall_seconds() -> int:
    return int(time.time())


class HttpSpeakerReader:
    """Reads a speaker with five sequential GETs; see Task 7 for why they are sequential.

    :class:`NetworkSpeakerReader` adds a sixth, ``/networkInfo``, under the same deadline.
    """

    def __init__(
        self,
        client: httpx2.Client,
        *,
        port: int = SPEAKER_PORT,
        budget_s: float,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], int] = _wall_seconds,
    ) -> None:
        """Keep the client, whose timeout bounds each read, and the budget for a whole speaker.

        ``clock`` is the monotonic clock the budget runs on; ``now`` is the wall clock, in epoch
        seconds, that a clock reading is stamped with.
        """
        self._client = client
        self._port = port
        self._budget_s = budget_s
        self._monotonic = clock
        self._now = now

    def read(self, device: DeviceRef) -> SpeakerReading:
        """Read one speaker. Anything that did not answer, or answered garbage, is unreachable.

        Unanswered is never short: a speaker that did not answer says nothing about its presets.
        One deadline spans every request to the speaker, so one that answers each request slowly
        but inside its timeout still cannot hold the pass past ``budget_s``. That includes the
        clock: an unreadable clock is only ``clock_epoch=None``, but a spent budget is unreachable.
        A :class:`NetworkSpeakerReader` makes its sixth GET last, under the same deadline, and
        nothing about it changes the verdict: any failure of it, a budget spent before it
        included, is only ``network=None``.
        """
        deadline = Deadline.after(self._budget_s, clock=self._monotonic)
        try:
            info = parse_info(self._get(device, "/info", deadline))
            presets = parse_presets(self._get(device, "/presets", deadline))
            radio_ready = parse_radio_ready(self._get(device, "/sources", deadline))
            now_playing = self._get(device, "/now_playing", deadline, keep_error_body=True)
            playing = parse_now_playing(now_playing)
            wedged = wedged_by(playing)
            clock_epoch, clock_read_at = self._clock(device, deadline)
            network = self._network_info(device, info, deadline)
        except _UNANSWERED as exc:
            return SpeakerReading(device=device, reachable=False, error=describe_exception(exc))
        return SpeakerReading(
            device=device,
            reachable=True,
            info=info,
            presets=presets,
            radio_ready=radio_ready,
            wedged=wedged,
            playing=playing,
            clock_epoch=clock_epoch,
            clock_read_at=clock_read_at,
            network=network,
        )

    def read_now_playing(self, device: DeviceRef) -> SpeakerReading:
        """Read only ``/info`` and ``/now_playing``, under a deadline of its own: what the wedge step decides on.

        The wedge repair reads a speaker twice before its POWER press and once after it, and each
        read decides on the speaker's own id and on what it plays. A failure of an endpoint it
        does not use (``/presets``, ``/sources``, ``/clockTime``) is no answer about the wedge, so
        those are not read: the reading carries ``info``, ``wedged`` and ``playing`` only, and is
        no reading a pass classifies. It is unreachable as :meth:`read` is, for these two GETs.
        """
        deadline = Deadline.after(self._budget_s, clock=self._monotonic)
        try:
            info = parse_info(self._get(device, "/info", deadline))
            playing = parse_now_playing(self._get(device, "/now_playing", deadline, keep_error_body=True))
        except _UNANSWERED as exc:
            return SpeakerReading(device=device, reachable=False, error=describe_exception(exc))
        return SpeakerReading(device=device, reachable=True, info=info, wedged=wedged_by(playing), playing=playing)

    def read_clock(self, device: DeviceRef) -> ClockReading:
        """Read only ``/clockTime``, under a deadline of its own, and stamp it with the wall clock.

        The clock repair reads a speaker's clock before and after setting it, so this is one GET,
        not a whole speaker read. A clock that did not answer, or answered garbage, has no epoch.
        """
        deadline = Deadline.after(self._budget_s, clock=self._monotonic)
        try:
            epoch = parse_clock(self._get(device, "/clockTime", deadline))
        except _UNANSWERED:
            epoch = None
        return ClockReading(epoch=epoch, read_at=self._now())

    def _clock(self, device: DeviceRef, deadline: Deadline) -> tuple[int | None, int | None]:
        try:
            epoch = parse_clock(self._get(device, "/clockTime", deadline))
        except _UNANSWERED:
            # Whatever failed, a spent budget is the speaker's fault, not the clock's.
            if deadline.expired():
                raise
            return None, None
        return epoch, (None if epoch is None else self._now())

    def _network_info(self, device: DeviceRef, info: SpeakerInfo, deadline: Deadline) -> NetworkInfo | None:
        """The sixth read, which only :class:`NetworkSpeakerReader` makes: none here."""
        return None

    def _get(self, device: DeviceRef, path: str, deadline: Deadline, *, keep_error_body: bool = False) -> bytes:
        # httpx2.URL builds the request from host/port parts and brackets an IPv6 host itself;
        # an f-string here would put a bare "::1:8090" in the URL, which httpx2 then reads as
        # a (nonsensical) port.
        url = httpx2.URL(scheme="http", host=device.ip, port=self._port, path=path)
        # Checked before connecting too: a request started after the deadline would spend up to a
        # whole connect timeout on a speaker already given up on. Named as the request NOT sent.
        if deadline.expired():
            raise SpeakerBodyError(f"speaker budget of {deadline.seconds:g} s spent before GET {path}")
        try:
            with bounded_by(deadline), self._client.stream("GET", url, headers=UNENCODED) as response:
                if response.is_error and not keep_error_body:
                    response.raise_for_status()
                return read_capped(response, limit=MAX_BODY_BYTES, deadline=deadline)
        except BodyRefusedError as exc:
            raise SpeakerBodyError(f"{url}: {exception_text(exc)}") from exc


class NetworkSpeakerReader(HttpSpeakerReader):
    """Reads a speaker as :class:`HttpSpeakerReader` does, then ``/networkInfo`` for the Wi-Fi set.

    Used only while Wi-Fi sampling is on. The sixth GET is advisory: whatever happens to it, the
    reading is the one the five reads made, with ``network=None``. A speaker ``[watchdog.wifi]
    exclude`` names is never asked: the set never holds it, so its answer would be read for nothing.
    """

    def __init__(
        self,
        client: httpx2.Client,
        *,
        budget_s: float,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], int] = _wall_seconds,
        exclude: Collection[str] = (),
    ) -> None:
        """Keep what :class:`HttpSpeakerReader` keeps, on the speakers' own port, and the speakers
        never asked for ``/networkInfo``.
        """
        super().__init__(client, budget_s=budget_s, clock=clock, now=now)
        self._exclude = exclude

    def _network_info(self, device: DeviceRef, info: SpeakerInfo, deadline: Deadline) -> NetworkInfo | None:
        """Read ``/networkInfo`` under the speaker's deadline; any failure is only ``None``.

        The exclude list is judged on the identity the reading resolves to after ``/info``, the one
        the Wi-Fi set judges it on: a speaker listed by its address alone is excluded by the name
        or id its ``/info`` gives.
        """
        named = SpeakerReading(device=device, reachable=True, info=info).resolved().device
        if excludes(self._exclude, device_id=named.device_id, name=named.name):
            return None
        # Every failure ends here, inside read()'s try: one that escaped would make a speaker that
        # answered all five reads unreachable over a read only the Wi-Fi set needs (plan M2).
        try:
            return parse_network_info(self._get(device, "/networkInfo", deadline))
        except _UNANSWERED:
            return None
