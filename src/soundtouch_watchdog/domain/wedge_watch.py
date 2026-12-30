"""How long each speaker has read wedged between the passes, and when to ask for its POWER press.

Pure, and in memory only: a restart starts every count anew. ``serve`` looks at every speaker once
per ``look_every_s`` and tells :class:`WedgeWatch` which read wedged. A speaker that did so without
a break for ``press_after_s`` is stuck, and the watch asks ONCE for a pass that may press it. The
pass decides as ever (:mod:`.wedge_choice`: latch, windows, holds, cooldown), so a refused press is
not asked for again until the speaker was seen free, or until a press of another speaker in the same
pass was what it waited for.

Every time here is a monotonic one, so a host clock set in between moves no count.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from .wedge_repair import AfterPress

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from .wedge_repair import WedgeRecord

__all__ = ["Looked", "WedgeWatch", "WedgeWatchPolicy", "lets_next_press_follow"]


@dataclass(frozen=True, slots=True, kw_only=True)
class WedgeWatchPolicy:
    """How often ``serve`` looks between the passes, and how long a speaker must read wedged.

    Attributes:
        look_every_s: Seconds between two looks.
        press_after_s: Seconds a speaker must have read wedged without a break before a press is
            asked for.
    """

    look_every_s: int
    press_after_s: int

    @property
    def longest_gap_s(self) -> int:
        """The most seconds between two wedged readings that still count as one stretch.

        Two intervals leave room for a pass between two looks; past it nobody knows what the
        speaker did in between.
        """
        return max(self.press_after_s, 2 * self.look_every_s)


@dataclass(frozen=True, slots=True)
class Looked:
    """What one look changed.

    Attributes:
        began: Speakers that read wedged for the first time, or again after a gap too long to bridge.
        ended: Speakers that no longer read wedged, or gave no answer.
    """

    began: frozenset[str]
    ended: frozenset[str]


@dataclass(frozen=True, slots=True)
class _Stretch:
    first: float
    last: float


@dataclass(slots=True)
class WedgeWatch:
    """Each speaker's unbroken wedged stretch, by device id, and which presses were asked for.

    It holds one entry per wedged speaker of the latest look, so it never outgrows the site.
    """

    _stretches: dict[str, _Stretch] = field(default_factory=dict[str, _Stretch])
    _asked: frozenset[str] = frozenset()
    _waits_for_regular_pass: bool = False
    _looked_at: float | None = None

    def wait_s(self, now: float, *, policy: WedgeWatchPolicy) -> float:
        """Seconds until the next look is due; 0 when it is due now or none was made yet."""
        if self._looked_at is None:
            return 0.0
        return max(0.0, self._looked_at + policy.look_every_s - now)

    def tried(self, now: float) -> None:
        """A look was made at ``now``, whether or not it read anything: the next one is an interval off."""
        self._looked_at = now

    def looked(self, wedged: Collection[str], now: float, *, policy: WedgeWatchPolicy) -> Looked:
        """Take in one look: the ids of every speaker that read wedged.

        A speaker that is not among them ends its stretch, one that gave no answer included: a
        speaker that restarts shows SETUP for a moment, and the two must not add up.

        Args:
            wedged: The ids, as each speaker gave its own.
            now: Monotonic seconds of the look.
            policy: How far two readings may lie apart.

        Returns:
            Whose stretch began and whose ended.
        """
        before = self._stretches
        bridged = {d for d in wedged if d in before and now - before[d].last <= policy.longest_gap_s}
        self._stretches = {d: replace(before[d], last=now) if d in bridged else _Stretch(now, now) for d in wedged}
        self._asked &= bridged
        return Looked(began=frozenset(wedged) - bridged, ended=frozenset(before) - frozenset(wedged))

    def stuck(self, now: float, *, policy: WedgeWatchPolicy) -> frozenset[str]:
        """Every speaker that read wedged for ``press_after_s`` without a break, and did so lately."""
        return frozenset(
            device_id
            for device_id, stretch in self._stretches.items()
            if stretch.last - stretch.first >= policy.press_after_s and now - stretch.last <= policy.longest_gap_s
        )

    def ask(self, now: float, *, policy: WedgeWatchPolicy) -> frozenset[str]:
        """The stuck speakers to run a pass for now, each named once; empty when there is nothing to ask.

        All that are stuck count as asked for, since the one pass judges them all.
        """
        stuck = self.stuck(now, policy=policy)
        new = frozenset[str]() if self._waits_for_regular_pass else stuck - self._asked
        if new:
            self._asked |= stuck
        return new

    def passed(self, attempts: Mapping[str, WedgeRecord], *, regular: bool) -> None:
        """Take in a completed pass.

        A pass presses at most one speaker, so once it tried one the others are asked for again:
        a house stuck after a power cut is freed one speaker per look. After a press whose read
        decided nothing, they wait until a regular pass has judged it: a press that wakes a speaker
        into playback stops further presses, and nobody knows yet whether this one did.

        Args:
            attempts: Each speaker the pass's wedge step tried, with what came of it.
            regular: The pass was a site or station pass, which judges earlier presses.
        """
        if regular:
            self._waits_for_regular_pass = False
        if not attempts:
            return
        self._asked = frozenset(attempts)
        if not all(lets_next_press_follow(record) for record in attempts.values()):
            self._waits_for_regular_pass = True


def lets_next_press_follow(record: WedgeRecord) -> bool:
    """Another speaker may be pressed before a regular pass judged ``record``.

    Args:
        record: What came of the last wedge step.

    Returns:
        ``True`` when no key was sent, or the speaker read standby right after it.
    """
    return not record.may_have_pressed or record.after is AfterPress.STANDBY
