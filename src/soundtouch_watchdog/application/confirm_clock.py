"""How much of each alert's confirm hold is left, measured in the time that passed.

A hold's end is stored as a time of the host's clock (``KeyState.confirm_at``), and that clock can
be set while the hold runs: a host that starts before its time is set jumps forward and would end
the hold at once. ``serve`` runs on across such a jump, so it can remember what was left of every
hold on a clock nobody sets, and state each end anew on the host's clock before a pass reads it.

What it knows ends with the process: a hold armed before a restart is taken as it is stored, and so
is any hold the ``repair`` command reads. The monotonic clock stands still while the host is
suspended, so a hold then goes on for what was left of it.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from ..domain.watch import AlertKey, KeyState

__all__ = ["ConfirmClock"]

#: How far a stored end may lie from the remembered one before the host's clock counts as set.
#: The host's time comes in whole seconds and is read a moment apart from the monotonic one, so the
#: two disagree by a second or so on every pass; moving an end for that would only shift rechecks.
_AGREES_WITHIN_S = 2


class ConfirmClock:
    """Remembers, from pass to pass of one process, when each confirm hold ends in time that passed.

    Args:
        monotonic: A clock nobody sets; ``time.monotonic`` in production.
    """

    def __init__(self, monotonic: Callable[[], float]) -> None:
        """Remember nothing yet."""
        self._monotonic = monotonic
        self._read_at = monotonic()
        self._ends: dict[AlertKey, float] = {}

    def restated(self, keys: Mapping[AlertKey, KeyState], *, now: int) -> Mapping[AlertKey, KeyState]:
        """``keys`` with the end of each remembered hold stated on the host's clock as it is now.

        The answer comes from what the last completed pass left, never from the stored end, so a
        pass that saved it and then failed moves nothing twice.

        Args:
            keys: The keys as they were loaded.
            now: The pass's time, epoch seconds, read just before this call.

        Returns:
            The keys to run the pass with.

        Examples:
            >>> from soundtouch_watchdog.domain.findings import FindingKind
            >>> from soundtouch_watchdog.domain.watch import AlertKey, KeyState
            >>> key = AlertKey(FindingKind.SERVICE_DOWN, "service")
            >>> held = {key: KeyState(1, 100, 100, "AfterTouch service", "refused", confirm_at=400)}
            >>> passed = iter([0.0, 0.0, 60.0])
            >>> clock = ConfirmClock(lambda: next(passed))
            >>> clock.remember(clock.restated(held, now=100), now=100)
            >>> clock.restated(held, now=9160)[key].confirm_at
            9400
        """
        self._read_at = self._monotonic()
        return {key: self._restated(key, state, now=now) for key, state in keys.items()}

    def remember(self, keys: Mapping[AlertKey, KeyState], *, now: int) -> None:
        """Take over the holds a completed pass left.

        Args:
            keys: The keys the pass saved.
            now: The pass's time, as :meth:`restated` was given it.
        """
        self._ends = {
            key: self._read_at + state.confirm_at - now for key, state in keys.items() if state.confirm_at is not None
        }

    def _restated(self, key: AlertKey, state: KeyState, *, now: int) -> KeyState:
        ends = self._ends.get(key)
        if ends is None or state.confirm_at is None:
            return state
        confirm_at = now + math.ceil(ends - self._read_at)
        return (
            state if abs(confirm_at - state.confirm_at) <= _AGREES_WITHIN_S else replace(state, confirm_at=confirm_at)
        )
