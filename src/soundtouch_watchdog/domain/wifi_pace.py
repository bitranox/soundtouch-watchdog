"""How far apart a speaker's stored samples were taken, told from the samples themselves.

The interval is a setting, and a sample does not say under which one it was taken. The report needs
to know: it turns samples into minutes, and says how many a day should have. :func:`paced` reads the
interval off the gaps between samples, looking at most :data:`_AHEAD` gaps ahead, so it holds a few
samples whatever their number.

What the sampler promises makes that possible: an interval divides the hour, is 30 seconds at
least, and a sample's time is a multiple of it. A gap shorter than the interval in force therefore
proves a shorter one. A longer gap proves nothing, because samples go missing; only when no two of
the samples ahead are closer, most are exactly that far apart and they sit on the longer interval's
own grid, is it a longer interval.

Some cases the samples cannot tell apart. In each a sample stands for no more than the time up to the
next one.

* Read as a longer interval, so that missing time goes untold: every second round missing (or every
  third, and so on) for the whole look-ahead, or for most of it at the first samples there are; and
  the last sample before a change to a longer interval, when it sits on that one's grid as well,
  also when an outage lies between.
* Read as missing samples, though the setting was changed: a longer interval of which fewer than three
  gaps follow, or most of whose samples ahead are missing; the first samples there are, when the
  interval changes within six gaps of them; and two changes within the look-ahead.
* A single sample is taken at today's setting.

A change to a longer interval also leaves a stretch without samples that nobody missed, from the last
of the old ones to the first minute on the new grid. It is told as what it is, time without samples,
and is shorter than one new interval.

Pure: no I/O, no clock.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from itertools import pairwise, takewhile
from typing import TYPE_CHECKING

from .wifi import HOUR_S

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from .wifi_report import Reading

__all__ = ["LOOK_AHEAD_S", "LOOK_BACK_S", "PacedReading", "paced"]

#: Gaps looked at to tell a longer interval from missing samples.
_AHEAD = 12
#: How often the longer gap has to be among them: fewer are a coincidence.
_LEAST_SEEN = 3
#: The shortest interval the settings take, and the longest: once an hour.
_SHORTEST_S = 30
_LONGEST_S = HOUR_S
#: How long before a window the samples tell the interval it began at, whatever that was.
LOOK_BACK_S = _AHEAD * _LONGEST_S
#: How long after a window they still tell of a change to a longer interval late in it.
LOOK_AHEAD_S = _LEAST_SEEN * _LONGEST_S


@dataclass(frozen=True, slots=True)
class PacedReading:
    """A sample and the time it stands for.

    Attributes:
        reading: The sample.
        interval_s: Seconds between two samples when it was taken.
        stands_s: The seconds it stands for: the interval, or less when the next one came sooner.
    """

    reading: Reading
    interval_s: int
    stands_s: int


def paced(readings: Iterable[Reading], *, usual_s: int) -> Iterator[PacedReading]:
    """Each sample with the interval it was taken at.

    Args:
        readings: One speaker's samples, oldest first.
        usual_s: Today's setting, which holds until the samples say otherwise.
    """
    interval_s, opened, proven = usual_s, False, False
    held: deque[Reading] = deque()
    source = iter(readings)
    while True:
        for reading in source:
            held.append(reading)
            if len(held) > _AHEAD:
                break
        if not held:
            return
        gaps = [later.ts - earlier.ts for earlier, later in pairwise(held)]
        first = held.popleft()
        opening_s = None if opened else _opening(gaps, ts=first.ts)
        opened = True
        interval_s = opening_s or _interval(gaps, ts=first.ts, before_s=interval_s, proven=proven)
        proven = proven or gaps[:1] == [interval_s]
        yield PacedReading(first, interval_s, min(interval_s, gaps[0]) if gaps else interval_s)


def _opening(gaps: list[int], *, ts: int) -> int | None:
    """The interval the first samples there are came at, when enough of them agree on it."""
    run = sum(1 for _ in takewhile(lambda gap: gap == gaps[0], gaps))
    if run < _LEAST_SEEN or 2 * run < len(gaps):
        return None
    return gaps[0] if _settable(gaps[0]) and ts % gaps[0] == 0 else None


def _interval(gaps: list[int], *, ts: int, before_s: int, proven: bool) -> int:
    """The interval in force at ``ts``, by the gaps from there on and the interval before."""
    shortest = min(gaps, default=before_s)
    if not _settable(shortest):
        return before_s
    if gaps and gaps[0] < before_s:
        # A new interval starts on its own grid: the last sample of the old one stands until there.
        last_of_it = proven and gaps[0] > shortest and ts % before_s == 0
        return before_s if last_of_it else shortest
    seen = gaps.count(shortest)
    longer = shortest > before_s and ts % shortest == 0
    return shortest if longer and seen >= _LEAST_SEEN and 2 * seen >= len(gaps) else before_s


def _settable(interval_s: int) -> bool:
    return _SHORTEST_S <= interval_s <= _LONGEST_S and HOUR_S % interval_s == 0
