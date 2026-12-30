"""Press a speaker's POWER key over its local HTTP API, exactly as the front-panel button does.

The key is two requests to ``POST :8090/key``: ``<key state="press" ...>POWER</key>`` and then the
same with ``state="release"``. The firmware acts on the press alone (measured on firmware 27, from
standby): a release that never arrives leaves the speaker awake and working. ``sender`` is a free
label the firmware echoes back. Built only for a live wedge repair
(:func:`~soundtouch_watchdog.composition.key_presser_for`); no read path holds one.

A failed press says whether the speaker can have taken it
(:class:`~soundtouch_watchdog.domain.wedge_repair.PressFailure`), by the one rule of
:mod:`soundtouch_watchdog.adapters.http_post`: a connect that failed sent nothing and a client
error is the speaker refusing the key, so the release is not sent after either. After any other
press the release is sent, as the button does it.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from soundtouch_watchdog.adapters.http_post import PostFailure
from soundtouch_watchdog.domain.wedge_repair import PressAttempt, PressFailure

from .writer import SpeakerWriter, post_xml

if TYPE_CHECKING:
    from collections.abc import Mapping

    import httpx2

    from soundtouch_watchdog.adapters.http_body import Deadline
    from soundtouch_watchdog.domain.readings import DeviceRef

__all__ = ["POWER_KEY", "HttpKeyPresser"]

#: What the front-panel POWER button sends, per state. ``sender="Gabbo"`` is what published
#: SoundTouch key examples send; one community toolkit says a speaker takes a key only with that
#: sender, which no test here has checked, so it is sent exactly as they send it.
POWER_KEY = '<key state="{state}" sender="Gabbo">POWER</key>'

#: What each answer that is no yes says of one request of the pair.
_FAILURES: Final[Mapping[PostFailure, PressFailure]] = MappingProxyType(
    {
        PostFailure.NOT_SENT: PressFailure.NOT_SENT,
        PostFailure.REFUSED: PressFailure.REFUSED,
        PostFailure.UNKNOWN: PressFailure.UNKNOWN,
    }
)


class HttpKeyPresser(SpeakerWriter):
    """Presses POWER on speakers at their own addresses, each press and release under one deadline.

    Examples:
        >>> set(_FAILURES) == set(PostFailure)
        True
    """

    def press_power(self, device: DeviceRef) -> PressAttempt:
        """Press POWER on ``device`` once, press then release; never raises for a failure.

        Args:
            device: The speaker, at the address it answered on.

        Returns:
            The attempt: a success when the speaker took the press and its release, else why not.
        """
        deadline = self._deadline()
        url = self._url(device.ip, "/key")
        with self._client() as client:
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
    answer = post_xml(client, url, POWER_KEY.format(state=state).encode(), deadline=deadline)
    if answer.failure is None:
        return PressAttempt(f"{what}: taken")
    return PressAttempt(f"{what}: {answer.said}", _FAILURES[answer.failure])
