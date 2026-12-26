"""One pass over a speaker's stored samples, into the history a page draws.

The daily report (:mod:`.wifi_fold`) tells whole days; a page wants the last 24 hours, 7 or 30 days up
to now, in few enough points for a phone. What one sample says (:attr:`~.wifi_report.Reading.state`)
and how long it stands for (:func:`~.wifi_pace.paced`) come from the same places as in the report, so
page and mail never disagree about a dropout.

Nothing is thinned away: every sample counts in its bucket, by its signal and by the seconds it stands
for, so one lost minute of a month still shows. The stretches and changes listed beside the buckets are
capped at the newest, with the count of all of them. :func:`fold_history` takes the samples one at a
time and holds the buckets, the capped lists and one open bucket's tally: its memory does not grow with
the samples.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from .wifi import HOUR_S
from .wifi_fold import SignalTally
from .wifi_pace import paced
from .wifi_report import HourState, Link

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from .wifi_pace import PacedReading
    from .wifi_report import Reading

__all__ = [
    "CHANGES_KEPT",
    "MOST_BUCKETS",
    "STRETCHES_KEPT",
    "HistoryBucket",
    "HistoryRange",
    "HistoryWindow",
    "RadioChange",
    "Stretch",
    "WifiHistory",
    "fold_history",
    "history_window",
]

#: The most points of one history.
MOST_BUCKETS = 300
#: The newest stretches of trouble or missing samples listed; the buckets hold the time of all.
STRETCHES_KEPT = 100
#: The newest changes of the radio listed.
CHANGES_KEPT = 100


class HistoryRange(StrEnum):
    """How far back a history reaches."""

    DAY = "24h"
    WEEK = "7d"
    MONTH = "30d"


#: Seconds each range reaches back, and the width of its buckets: whole samples of a minute in each.
_SPANS_S = {
    HistoryRange.DAY: (24 * HOUR_S, 300),
    HistoryRange.WEEK: (7 * 24 * HOUR_S, 2400),
    HistoryRange.MONTH: (30 * 24 * HOUR_S, 3 * HOUR_S),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoryWindow:
    """The time one history covers.

    Attributes:
        start: Where its first bucket begins, epoch seconds: on the grid of its width, so the
            buckets of two requests a minute apart are the same ones.
        end: The moment asked for; the last bucket may reach past it.
        width_s: Seconds of one bucket.
    """

    start: int
    end: int
    width_s: int

    @property
    def count(self) -> int:
        """The number of buckets."""
        return -(-(self.end - self.start) // self.width_s)


def history_window(asked: HistoryRange, *, now: int) -> HistoryWindow:
    """The window of a range that ends now, at least as long as the range.

    Args:
        asked: How far back.
        now: Epoch seconds.

    Examples:
        >>> window = history_window(HistoryRange.WEEK, now=1_796_400_017)
        >>> window.count, window.width_s
        (253, 2400)
    """
    reach_s, width_s = _SPANS_S[asked]
    return HistoryWindow(start=(now - reach_s) // width_s * width_s, end=now, width_s=width_s)


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoryBucket:
    """One point of the graph.

    Attributes:
        start: Where it begins, epoch seconds.
        samples: The samples taken in it, a failed one included.
        weakest_dbm: The weakest signal; ``None`` when no sample in it told one.
        median_dbm: The middle signal; ``None`` like the weakest.
        strongest_dbm: The strongest signal; ``None`` like the weakest.
        seconds: The time each state stood for in it; a state that did not occur is absent.
    """

    start: int
    samples: int
    weakest_dbm: int | None
    median_dbm: int | None
    strongest_dbm: int | None
    seconds: Mapping[HourState, int]


@dataclass(frozen=True, slots=True)
class Stretch:
    """Time in one state other than fine, unbroken.

    Attributes:
        state: The state; :attr:`~.wifi_report.HourState.NO_SAMPLES` for a gap.
        start: Epoch seconds.
        end: Epoch seconds, the first moment no longer in it.
    """

    state: HourState
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class RadioChange:
    """The speaker moved to another access point or channel.

    Attributes:
        ts: The minute the new radio was first seen, epoch seconds.
        before: The radio before.
        after: The radio after.
    """

    ts: int
    before: Link
    after: Link


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiHistory:
    """One speaker's history.

    Attributes:
        window: The time it covers.
        buckets: Every bucket of the window, oldest first, one without samples included.
        stretches: The newest stretches that were not fine, oldest first.
        stretch_count: All of them, the unlisted ones included.
        changes: The newest changes of the radio, oldest first.
        change_count: All of them.
        first_link: The radio in use when the window began or the first one told after; ``None``
            when none was.
        link: The radio told last; ``None`` when none was.
        first_sample: The first sample in the window, epoch seconds; ``None`` without one.
        last_sample: The last one.
    """

    window: HistoryWindow
    buckets: tuple[HistoryBucket, ...]
    stretches: tuple[Stretch, ...]
    stretch_count: int
    changes: tuple[RadioChange, ...]
    change_count: int
    first_link: Link | None
    link: Link | None
    first_sample: int | None
    last_sample: int | None


class _Buckets:
    def __init__(self, window: HistoryWindow) -> None:
        self._window = window
        self._seconds = [Counter[HourState]() for _ in range(window.count)]
        self._levels: list[tuple[int | None, int | None, int | None]] = [(None, None, None)] * window.count
        self._samples = [0] * window.count
        self._open = 0
        self._tally = SignalTally()

    def _index(self, ts: int) -> int:
        return (ts - self._window.start) // self._window.width_s

    def add_sample(self, ts: int, dbm: int | None) -> None:
        index = self._index(ts)
        if index != self._open:
            self._settle()
            self._open, self._tally = index, SignalTally()
        self._samples[index] += 1
        if dbm is not None:
            self._tally.add(dbm)

    def add_time(self, state: HourState, start: int, end: int) -> None:
        while start < end:
            index = self._index(start)
            until = min(end, self._window.start + (index + 1) * self._window.width_s)
            self._seconds[index][state] += until - start
            start = until

    def _settle(self) -> None:
        self._levels[self._open] = (self._tally.weakest, self._tally.median(), self._tally.strongest)

    def told(self) -> tuple[HistoryBucket, ...]:
        self._settle()
        return tuple(
            HistoryBucket(
                start=self._window.start + index * self._window.width_s,
                samples=self._samples[index],
                weakest_dbm=weakest,
                median_dbm=median,
                strongest_dbm=strongest,
                seconds=dict(self._seconds[index]),
            )
            for index, (weakest, median, strongest) in enumerate(self._levels)
        )


class _HistoryFold:
    def __init__(self, window: HistoryWindow, *, usual_s: int) -> None:
        self._window = window
        self._interval_s = usual_s
        self._buckets = _Buckets(window)
        self._covered = window.start
        self._open: Stretch | None = None
        self._stretches: deque[Stretch] = deque(maxlen=STRETCHES_KEPT)
        self._stretch_count = 0
        self._changes: deque[RadioChange] = deque(maxlen=CHANGES_KEPT)
        self._change_count = 0
        self._first_link: Link | None = None
        self._link: Link | None = None
        self._first_sample: int | None = None
        self._last_sample: int | None = None

    def add(self, sample: PacedReading) -> None:
        """Count a sample; one before the window counts for the time it reaches into it, and its radio."""
        reading = sample.reading
        self._interval_s = sample.interval_s
        if reading.ts >= self._window.start:
            self._stands(HourState.NO_SAMPLES, until=reading.ts)
            self._count(reading)
        self._stands(reading.state, until=min(reading.ts + sample.stands_s, self._window.end))
        self._see_radio(reading)

    def _count(self, reading: Reading) -> None:
        # A signal beside "on no network" is one of the connection it just lost.
        dbm = None if reading.state is HourState.OFF_WIFI else reading.signal_dbm
        self._buckets.add_sample(reading.ts, dbm)
        self._first_sample = reading.ts if self._first_sample is None else self._first_sample
        self._last_sample = reading.ts

    def _stands(self, state: HourState, *, until: int) -> None:
        """The time from where the samples reached to ``until`` was in ``state``."""
        start = self._covered
        if until <= start:
            return
        self._covered = until
        self._buckets.add_time(state, start, until)
        if self._open is not None and self._open.state is state:
            self._open = Stretch(state, self._open.start, until)
            return
        self._close()
        self._open = None if state is HourState.OK else Stretch(state, start, until)

    def _close(self) -> None:
        if self._open is not None:
            self._stretches.append(self._open)
            self._stretch_count += 1
        self._open = None

    def _see_radio(self, reading: Reading) -> None:
        link = reading.link
        if link is None or reading.state in (HourState.LOST, HourState.OFF_WIFI):
            return
        inside = reading.ts >= self._window.start
        if inside and self._link is not None and link != self._link:
            self._changes.append(RadioChange(reading.ts, self._link, link))
            self._change_count += 1
        if self._first_link is None or not inside:
            self._first_link = link
        self._link = link

    def told(self) -> WifiHistory:
        """The history, once every sample was added."""
        # The sample of the running round may still be on its way: only one a whole interval late is missing.
        if self._window.end - self._covered >= self._interval_s:
            self._stands(HourState.NO_SAMPLES, until=self._window.end)
        self._close()
        return WifiHistory(
            window=self._window,
            buckets=self._buckets.told(),
            stretches=tuple(self._stretches),
            stretch_count=self._stretch_count,
            changes=tuple(self._changes),
            change_count=self._change_count,
            first_link=self._first_link,
            link=self._link,
            first_sample=self._first_sample,
            last_sample=self._last_sample,
        )


def fold_history(readings: Iterable[Reading], *, window: HistoryWindow, usual_s: int) -> WifiHistory:
    """Fold one speaker's samples into its history.

    Args:
        readings: Its samples, oldest first, from :data:`~.wifi_pace.LOOK_BACK_S` before the window
            up to its end. Those before it tell the interval and the radio it began with.
        window: The time to cover.
        usual_s: Seconds between two samples by today's setting.
    """
    fold = _HistoryFold(window, usual_s=usual_s)
    for sample in paced(readings, usual_s=usual_s):
        if sample.reading.ts >= window.end:
            break
        fold.add(sample)
    return fold.told()
