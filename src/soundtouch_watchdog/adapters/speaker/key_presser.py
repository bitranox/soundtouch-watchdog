"""Press a speaker's POWER key over its local HTTP API, exactly as the front-panel button does.

The key is two requests to ``POST :8090/key``: ``<key state="press" ...>POWER</key>`` and then the
same with ``state="release"``. The firmware acts on the pair; a press whose release never arrives
leaves the key held. ``sender`` is a free label the firmware echoes back. Built only for a live
wedge repair (:func:`~soundtouch_watchdog.composition.key_presser_for`); no read path holds one.

A failed press says whether the speaker can have taken it
(:class:`~soundtouch_watchdog.domain.wedge_repair.PressFailure`): a connect that failed sent
nothing and a client error is the speaker refusing the key, so the release is not sent after
either. After any other press the release is sent, since the key may be down.
"""

from __future__ import annotations

import time
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2

from soundtouch_watchdog.adapters.deadline_transport import DeadlineTransport, bounded_by
from soundtouch_watchdog.adapters.http_body import UNENCODED, BodyRefusedError, Deadline, read_capped
from soundtouch_watchdog.domain.text import exception_text
from soundtouch_watchdog.domain.wedge_repair import PressAttempt, PressFailure

from .parse import MAX_BODY_BYTES
from .reader import SPEAKER_PORT

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.domain.readings import DeviceRef

__all__ = ["POWER_KEY", "HttpKeyPresser"]

#: What the front-panel POWER button sends, per state. ``sender="Gabbo"`` is what published
#: SoundTouch key examples send; one community toolkit says a speaker takes a key only with that
#: sender, which no test here has checked, so it is sent exactly as they send it.
POWER_KEY = '<key state="{state}" sender="Gabbo">POWER</key>'


class HttpKeyPresser:
    """Presses POWER on speakers at their own addresses, each press and release under one deadline."""

    def __init__(
        self,
        *,
        timeout_s: float,
        budget_s: float,
        port: int = SPEAKER_PORT,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep what bounds each press.

        Args:
            timeout_s: The client's per-read timeout (``timeouts.speaker_s``).
            budget_s: The deadline over the press and its release together (``timeouts.speaker_budget_s``).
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
        """The longest one :meth:`press_power` takes, press and release included."""
        return self._budget_s

    def press_power(self, device: DeviceRef) -> PressAttempt:
        """Press POWER on ``device`` once, press then release; never raises for a failure.

        Args:
            device: The speaker, at the address it answered on.

        Returns:
            The attempt: a success when the speaker took the press and its release, else why not.
        """
        deadline = Deadline.after(self._budget_s, clock=self._monotonic)
        transport = self._transport if self._transport is not None else DeadlineTransport()
        url = httpx2.URL(scheme="http", host=device.ip, port=self._port, path="/key")
        with httpx2.Client(timeout=self._timeout_s, transport=transport) as client:
            press = _send(client, url, "press", deadline)
            if not press.may_have_pressed:
                return press
            release = _send(client, url, "release", deadline)
        if not release.ok:
            # The press may be down: whatever the release met, the key is not known to be up.
            failure = PressFailure.NO_RELEASE if press.ok else PressFailure.UNKNOWN
            return PressAttempt(release.detail, failure)
        if not press.ok:
            return PressAttempt(f"{press.detail}; release taken", PressFailure.UNKNOWN)
        return PressAttempt("POWER press and release taken")


def _send(client: httpx2.Client, url: httpx2.URL, state: str, deadline: Deadline) -> PressAttempt:
    # One request of the pair, as an attempt of its own: its failure says what this request met.
    what = f"POST /key {state}"
    body = POWER_KEY.format(state=state).encode()
    headers = {**UNENCODED, "Content-Type": "application/xml"}
    try:
        with bounded_by(deadline), client.stream("POST", url, content=body, headers=headers) as response:
            read_capped(response, limit=MAX_BODY_BYTES, deadline=deadline)
            status = response.status_code
    except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
        return PressAttempt(f"{what}: {exception_text(exc)}", PressFailure.NOT_SENT)
    except (BodyRefusedError, httpx2.HTTPError) as exc:
        return PressAttempt(f"{what}: {exception_text(exc)}", PressFailure.UNKNOWN)
    if HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR:
        return PressAttempt(f"{what}: HTTP {status}", PressFailure.REFUSED)
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return PressAttempt(f"{what}: HTTP {status}", PressFailure.UNKNOWN)
    return PressAttempt(f"{what}: taken")
