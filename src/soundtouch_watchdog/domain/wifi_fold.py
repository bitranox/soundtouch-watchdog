"""One pass over a speaker's stored samples, into the records of the daily Wi-Fi report.

:func:`fold_speaker` takes the samples one at a time, oldest first, and keeps none of them: per
speaker it holds the sample before, one open hour and one open day (each a count per whole dBm value
of a fixed range, and a few counters), the finished days' records and the capped lists of
:class:`FoldRules`. So its memory grows with the days asked for, never with the samples or with how
often a speaker drops or changes its radio.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import accumulate
from typing import TYPE_CHECKING

from .text import clip, strip_control_characters
from .wifi import HOUR_S
from .wifi_report import (
    OTHER_LINKS,
    DayRow,
    HourCell,
    HourState,
    Link,
    LinkChange,
    LinkRun,
    LinkShare,
    Span,
    SpeakerReport,
    coarser_runs,
    leading_link,
    silent_for_long,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from datetime import tzinfo

    from .wifi_report import DayWindow, Reading

__all__ = ["RUNS_KEPT", "FoldRules", "fold_speaker", "ranked"]

#: The range a reading is counted in; one outside it counts at the nearer end.
_WEAKEST_DBM = -110
_STRONGEST_DBM = 0
#: Hits this far apart are one dropout in the text, and one bad spell in the HTML mail.
_SPAN_GAP_S = 300
_SPELL_GAP_S = 600
#: Spans, spells and changes kept per day; the rest is counted.
_KEPT_PER_DAY = 8
#: Radios told apart per speaker; a further one counts as "others".
_LINKS_KEPT = 12
#: Stretches of one radio kept per speaker; past them the lanes are drawn hour by hour.
RUNS_KEPT = 48
#: How long a radio still counts as the one in use while no sample tells it.
_LINK_HELD_S = 600
_NAME_CHARS = 60
#: Room for the changed host key's whole fix sentence, which has to stay pasteable.
_ERROR_CHARS = 400


@dataclass(frozen=True, slots=True, kw_only=True)
class FoldRules:
    """What the fold needs besides the samples.

    Attributes:
        windows: The days to report, oldest first, one after the other.
        interval_s: Seconds between two samples.
        tz: The zone times are shown in; ``None`` for the host's own.
    """

    windows: tuple[DayWindow, ...]
    interval_s: int
    tz: tzinfo | None


class _Signal:
    """The signal readings of an hour or a day, as a count per dBm value."""

    __slots__ = ("_counts", "_total", "weakest")

    def __init__(self) -> None:
        self._counts = [0] * (_STRONGEST_DBM - _WEAKEST_DBM + 1)
        self._total = 0
        self.weakest: int | None = None

    def add(self, dbm: int) -> None:
        clamped = min(max(dbm, _WEAKEST_DBM), _STRONGEST_DBM)
        self._counts[clamped - _WEAKEST_DBM] += 1
        self._total += 1
        self.weakest = clamped if self.weakest is None else min(self.weakest, clamped)

    def median(self) -> int | None:
        """The middle reading, the weaker of the two middle ones for an even count."""
        if self._total == 0:
            return None
        middle = (self._total + 1) // 2
        return next(dbm for dbm, seen in enumerate(accumulate(self._counts), start=_WEAKEST_DBM) if seen >= middle)


class _Spans:
    """Runs of bad samples, hits at most ``gap_s`` apart joined; the first few kept, all counted."""

    __slots__ = ("_gap_s", "_last", "_lost", "_silent", "_start", "count", "kept")

    def __init__(self, gap_s: int) -> None:
        self._gap_s = gap_s
        self._start = self._last = -1
        self._lost = self._silent = 0
        self.count = 0
        self.kept: list[tuple[int, int, int, int]] = []

    def add(self, ts: int, *, lost: bool) -> None:
        if self.count == 0 or ts - self._last > self._gap_s:
            self.close()
            self.count += 1
            self._start, self._lost, self._silent = ts, 0, 0
        self._last = ts
        self._lost += lost
        self._silent += not lost

    def close(self) -> None:
        """Keep the open run, while there is room for it."""
        if self._start >= 0 and len(self.kept) < _KEPT_PER_DAY:
            self.kept.append((self._start, self._last, self._lost, self._silent))
        self._start = -1


@dataclass(slots=True)
class _Hour:
    states: set[HourState] = field(default_factory=set[HourState])
    signal: _Signal = field(default_factory=_Signal)
    links: Counter[Link] = field(default_factory=Counter[Link])

    def cell(self, hour: int) -> HourCell:
        worst = next((state for state in HourState if state in self.states), HourState.NO_SAMPLES)
        used = self.links.most_common(1)
        return HourCell(hour=hour, state=worst, median_dbm=self.signal.median(), link=used[0][0] if used else None)


class _Day:
    """One open day: its counters, its open hour and the cells before it."""

    def __init__(self, window: DayWindow, rules: FoldRules) -> None:
        self._window = window
        self._rules = rules
        self._cells: list[HourCell] = []
        self._hour = _Hour()
        self._counts: Counter[HourState] = Counter()
        self._signal = _Signal()
        self._links: Counter[Link] = Counter()
        self._lost = _Spans(max(_SPAN_GAP_S, rules.interval_s))
        self._silent = _Spans(max(_SPAN_GAP_S, rules.interval_s))
        self._spells = _Spans(max(_SPELL_GAP_S, rules.interval_s))
        self._changes: list[LinkChange] = []
        self._change_count = 0
        self._last_change = 0
        self._tx_failed = self._resets = 0
        self._login_error: tuple[int, str] | None = None

    def add(self, reading: Reading, *, link: Link | None) -> None:
        self._open_hour(reading.ts)
        state = reading.state
        self._counts[state] += 1
        self._hour.states.add(state)
        if reading.signal_dbm is not None:
            self._hour.signal.add(reading.signal_dbm)
            self._signal.add(reading.signal_dbm)
        if link is not None:
            self._hour.links[link] += 1
            self._links[link] += 1
        self._note_trouble(reading, state)

    def _note_trouble(self, reading: Reading, state: HourState) -> None:
        if state is HourState.LOST:
            self._lost.add(reading.ts, lost=True)
            self._spells.add(reading.ts, lost=True)
        elif state is HourState.SILENT:
            self._silent.add(reading.ts, lost=False)
            self._spells.add(reading.ts, lost=False)
        elif state is HourState.NO_LOGIN and self._login_error is None:
            said = clip(strip_control_characters(reading.error or ""), _ERROR_CHARS)
            self._login_error = (reading.ts, said or reading.outcome.value)

    def changed(self, ts: int, *, before: Link, after: Link) -> None:
        self._hour.states.add(HourState.CHANGED)
        self._change_count += 1
        self._last_change = ts
        if len(self._changes) < _KEPT_PER_DAY:
            self._changes.append(LinkChange(ts=ts, at=self._clock(ts), before=before, after=after))

    def failed_transmits(self, grown: int, *, reset: bool) -> None:
        self._tx_failed += grown
        self._resets += reset

    def _open_hour(self, ts: int) -> None:
        while len(self._cells) < (ts - self._window.start) // HOUR_S:
            self._close_hour()

    def _close_hour(self) -> None:
        begins = self._window.start + len(self._cells) * HOUR_S
        self._cells.append(self._hour.cell(datetime.fromtimestamp(begins, tz=self._rules.tz).hour))
        self._hour = _Hour()

    def _clock(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, tz=self._rules.tz).strftime("%H:%M")

    def _told(self, spans: _Spans) -> tuple[Span, ...]:
        spans.close()
        return tuple(
            Span(
                ts=start,
                start=self._clock(start),
                end=self._clock(last),
                minutes=(last - start + self._rules.interval_s + 59) // 60,
                lost=lost,
                silent=silent,
            )
            for start, last, lost, silent in spans.kept
        )

    def row(self) -> DayRow:
        while len(self._cells) < self._window.hours:
            self._close_hour()
        failed_at, error = self._login_error or (0, None)
        return DayRow(
            window=self._window,
            cells=tuple(self._cells),
            samples=self._counts.total(),
            expected=(self._window.end - self._window.start) // self._rules.interval_s,
            lost=self._counts[HourState.LOST],
            silent=self._counts[HourState.SILENT],
            no_login=self._counts[HourState.NO_LOGIN],
            tx_failed=self._tx_failed,
            resets=self._resets,
            median_dbm=self._signal.median(),
            weakest_dbm=self._signal.weakest,
            links=tuple(LinkShare(link=link, samples=count) for link, count in self._links.most_common()),
            lost_spans=self._told(self._lost),
            lost_span_count=self._lost.count,
            silent_spans=self._told(self._silent),
            silent_span_count=self._silent.count,
            spells=self._told(self._spells),
            spell_count=self._spells.count,
            changes=tuple(self._changes),
            change_count=self._change_count,
            last_change_at=self._clock(self._last_change) if self._change_count else "",
            login_error=error,
            login_error_at="" if error is None else self._clock(failed_at),
            login_error_ts=failed_at,
        )


class _Runs:
    """The stretches of one radio over the window; dropped once there are too many.

    Only a sample that tells the radio counts: one that names it, or one without Wi-Fi, from which
    on the speaker is on none. The time between two of them stays with the radio before when it is
    short, whatever the samples in it were; past :data:`_LINK_HELD_S` no radio is known for it.

    The time on each radio and the radio of each hour are kept beside the stretches and stay whole
    when those are dropped: the fold tells few radios apart, and a window has few hours.
    """

    def __init__(self, rules: FoldRules) -> None:
        self._interval_s = rules.interval_s
        self._held_s = max(_LINK_HELD_S, rules.interval_s)
        self._until = rules.windows[0].start
        self._end = rules.windows[-1].end
        self._link: Link | None = None
        self._told_until = self._until
        self._runs: list[LinkRun] = []
        self._time: Counter[Link] = Counter()
        self._hour_ends = _hour_ends(rules.windows)
        self._hour_end = next(self._hour_ends)
        self._hour: Counter[Link | None] = Counter()
        self._hourly: list[Link | None] = []
        self.overflowed = False

    def tell(self, ts: int, link: Link | None) -> None:
        """Say which radio the sample at ``ts`` found in use; ``None`` for no Wi-Fi."""
        self._settle(ts)
        self._link = link
        self._told_until = ts + self._interval_s

    def close(self) -> None:
        """Count the time up to the window's end."""
        self._settle(self._end)

    def _settle(self, ts: int) -> None:
        if ts - self._told_until > self._held_s:
            self._credit(self._told_until)
            self._link = None
        self._credit(ts)

    def _credit(self, ts: int) -> None:
        """Count the time up to ``ts`` for the radio in use, hour by hour."""
        until = min(ts, self._end)
        if until <= self._until:
            return
        self._extend(until - self._until)
        while self._until < until:
            step = min(until, self._hour_end)
            self._hour[self._link] += step - self._until
            self._until = step
            if step == self._hour_end:
                self._hourly.append(leading_link(self._hour))
                self._hour = Counter()
                self._hour_end = next(self._hour_ends, self._end)

    def _extend(self, seconds: int) -> None:
        if self._link is not None:
            self._time[self._link] += seconds
        if self.overflowed:
            return
        if self._runs and self._runs[-1].link == self._link:
            self._runs[-1] = LinkRun(self._link, self._runs[-1].seconds + seconds)
        else:
            self._runs.append(LinkRun(self._link, seconds))
        self.overflowed = len(self._runs) > RUNS_KEPT

    def told(self) -> tuple[LinkRun, ...]:
        return tuple(self._runs)

    def radio_time(self) -> tuple[LinkRun, ...]:
        return tuple(LinkRun(link, seconds) for link, seconds in self._time.items())

    def hourly(self) -> tuple[Link | None, ...]:
        return tuple(self._hourly)


def _hour_ends(windows: Sequence[DayWindow]) -> Iterator[int]:
    """The end of each hourly cell, day by day; a day's last one ends with the day."""
    for window in windows:
        for hour in range(1, window.hours + 1):
            yield min(window.start + hour * HOUR_S, window.end)


class _SpeakerFold:
    def __init__(self, rules: FoldRules) -> None:
        self._rules = rules
        self._rows: list[DayRow] = []
        self._day = _Day(rules.windows[0], rules)
        self._runs = _Runs(rules)
        self._known: set[Link] = set()
        self._link: Link | None = None
        self._tx_failed: int | None = None
        self.latest: Reading | None = None

    def add(self, reading: Reading) -> None:
        inside = self._rules.windows[0].start <= reading.ts < self._rules.windows[-1].end
        if inside:
            self._open_day(reading.ts)
            self.latest = reading
        lost = reading.state is HourState.LOST
        link = None if lost else self._told_apart(reading.link)
        if link is not None or lost:
            self._runs.tell(reading.ts, link)
        if inside:
            self._day.add(reading, link=link)
            if link is not None and self._link is not None and link != self._link:
                self._day.changed(reading.ts, before=self._link, after=link)
        self._link = link or self._link
        self._count_transmits(reading.tx_failed, inside=inside)

    def _told_apart(self, link: Link | None) -> Link | None:
        if link is None or link in self._known:
            return link
        if len(self._known) >= _LINKS_KEPT:
            return OTHER_LINKS
        self._known.add(link)
        return link

    def _count_transmits(self, count: int | None, *, inside: bool) -> None:
        if count is None:
            return
        if inside and self._tx_failed is not None:
            reset = count < self._tx_failed
            self._day.failed_transmits(count if reset else count - self._tx_failed, reset=reset)
        self._tx_failed = count

    def _open_day(self, ts: int) -> None:
        while ts >= self._rules.windows[len(self._rows)].end:
            self._rows.append(self._day.row())
            self._day = _Day(self._rules.windows[len(self._rows)], self._rules)

    def report(self, device_id: str) -> SpeakerReport | None:
        if self.latest is None:
            return None
        self._open_day(self._rules.windows[-1].start)
        self._rows.append(self._day.row())
        self._runs.close()
        report = SpeakerReport(
            device_id=device_id,
            name=clip(strip_control_characters(self.latest.name), _NAME_CHARS) or device_id,
            address=self.latest.ip,
            days=tuple(self._rows),
            runs=self._runs.told(),
            radio_time=self._runs.radio_time(),
            hourly=self._runs.hourly(),
        )
        # The kept runs end where the fold gave up: only the hours cover the whole window.
        return replace(report, runs=coarser_runs(report, limit=RUNS_KEPT)) if self._runs.overflowed else report


def fold_speaker(device_id: str, readings: Iterable[Reading], *, rules: FoldRules) -> SpeakerReport | None:
    """Fold one speaker's samples into its part of the report.

    Args:
        device_id: The speaker.
        readings: Its samples, oldest first. One before the first window only says what came
            before: its radio and its transmit counter.
        rules: The days, the interval and the zone.

    Returns:
        The speaker's report, or ``None`` when no sample lies in the window.

    Examples:
        >>> from datetime import UTC, date
        >>> from .wifi import SshOutcome
        >>> from .wifi_report import Link, Reading, day_windows
        >>> rules = FoldRules(windows=day_windows(date(1970, 1, 1), days=1, tz=UTC), interval_s=60, tz=UTC)
        >>> lost = Reading(
        ...     ts=60, name="A", ip="192.0.2.1", reachable=False, outcome=SshOutcome.LOST,
        ...     link=None, signal_dbm=None, tx_failed=None, error=None,
        ... )  # fmt: skip
        >>> report = fold_speaker("F0F000000001", [lost], rules=rules)
        >>> report.last_day.lost, report.last_day.lost_spans[0].start, report.last_day.expected
        (1, '00:01', 1440)
    """
    fold = _SpeakerFold(rules)
    for reading in readings:
        fold.add(reading)
    return fold.report(device_id)


def ranked(speakers: Sequence[SpeakerReport], *, interval_s: int) -> tuple[SpeakerReport, ...]:
    """The speakers in the order a reader should meet them, by their last day.

    Most minutes without Wi-Fi first; then the longest silence, when it was long enough to be
    trouble; then a speaker with no sample, then one with no signal reading; then the weaker
    signal, then by name.

    Args:
        speakers: The speakers.
        interval_s: Seconds between two samples.
    """

    def order(speaker: SpeakerReport) -> tuple[int, int, bool, bool, int, str, str]:
        day = speaker.last_day
        silent = day.silent if silent_for_long(day, interval_s=interval_s) else 0
        known = day.median_dbm is not None
        return (-day.lost, -silent, day.samples > 0, known, day.median_dbm or 0, speaker.name, speaker.device_id)

    return tuple(sorted(speakers, key=order))
