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

One case cannot be told apart: a sampler that misses every second round for that long reads as one
sampling half as often. Each of its samples then stands for the time it really was alone in.

Pure: no I/O, no clock.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from .wifi import HOUR_S

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from .wifi_report import Reading

__all__ = ["PacedReading", "paced"]

#: Gaps looked at to tell a longer interval from missing samples.
_AHEAD = 12
#: How often the longer gap has to be among them: fewer are a coincidence.
_LEAST_SEEN = 3
#: The shortest interval the settings take.
_SHORTEST_S = 30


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
    interval_s = usual_s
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
        interval_s = _interval(gaps, ts=first.ts, before_s=interval_s)
        yield PacedReading(first, interval_s, min(interval_s, gaps[0]) if gaps else interval_s)


def _interval(gaps: list[int], *, ts: int, before_s: int) -> int:
    """The interval in force at ``ts``, by the gaps from there on and the interval before."""
    shortest = min(gaps, default=before_s)
    if shortest < _SHORTEST_S or HOUR_S % shortest:
        return before_s
    if gaps and gaps[0] < before_s:
        return shortest
    seen = gaps.count(shortest)
    longer = shortest > before_s and ts % shortest == 0
    return shortest if longer and seen >= _LEAST_SEEN and 2 * seen >= len(gaps) else before_s
