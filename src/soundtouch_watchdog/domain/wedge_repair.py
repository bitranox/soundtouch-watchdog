"""The wedge repair: one POWER press for a speaker stuck in setup, and what it did.

A wedged speaker answers ``/now_playing`` with ``SETUP`` or ``EVENT_IN_WRONG_STATE`` and plays
nothing until its state machine is moved on. The front-panel POWER key moves it on; it is a
toggle, so the repair presses only a speaker that read wedged twice, never a second time in one
window. The key is sent as the button sends it, a press and then its release: a press whose release
was never taken leaves the key held down, and the firmware acts on neither.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = ["PressAttempt", "PressFailure"]


class PressFailure(StrEnum):
    """Why a POWER press did not succeed, told apart by what the speaker can have done with it."""

    NOT_SENT = "not-sent"
    """No connection was made for the press: nothing reached the speaker, so nothing was pressed."""
    REFUSED = "refused"
    """The speaker answered the press with a client error (4xx) and took no key."""
    NO_RELEASE = "no-release"
    """The press was taken but its release was not: the key may be held down."""
    UNKNOWN = "unknown"
    """The press was sent, but no answer said it was taken: a timeout, a cut answer or a server error."""


@dataclass(frozen=True, slots=True)
class PressAttempt:
    """One POWER press sent to a speaker, press and release, and whether both were taken.

    A success says only that the speaker took the key; what it did with it is read afterwards.

    Attributes:
        detail: One line: what was sent, or why the attempt failed.
        failure: Why it did not succeed; ``None`` when the press and its release were both taken.

    Examples:
        >>> PressAttempt("press and release taken").ok
        True
        >>> PressAttempt("POST /key: timed out", PressFailure.UNKNOWN).may_have_pressed
        True
        >>> PressAttempt("POST /key: connection refused", PressFailure.NOT_SENT).may_have_pressed
        False
    """

    detail: str
    failure: PressFailure | None = None

    @property
    def ok(self) -> bool:
        """The speaker took the press and its release."""
        return self.failure is None

    @property
    def may_have_pressed(self) -> bool:
        """The speaker may have acted on the key: anything but a press that provably never landed."""
        return self.failure not in (PressFailure.NOT_SENT, PressFailure.REFUSED)
