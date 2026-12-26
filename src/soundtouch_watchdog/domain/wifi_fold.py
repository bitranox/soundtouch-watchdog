"""One pass over a speaker's stored samples, into the records of the daily Wi-Fi report.

:func:`fold_speaker` takes the samples one at a time, oldest first, and keeps none of them: per
speaker it holds the dozen samples :func:`.wifi_pace.paced` looks ahead, the sample before, one open
hour and one open day (each a count per whole dBm value of a fixed range, and a few counters), the
finished days' records and the capped lists of :class:`FoldRules`. So its memory grows with the days
asked for, never with the samples or with how often a speaker drops or changes its radio.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import accumulate
from typing import TYPE_CHECKING

from .text import clip, strip_control_characters
from .wifi import HOUR_S
from .wifi_pace import paced
from .wifi_report import (
    OTHER_LINKS,
    UNKNOWN_TROUBLE_MIN,
    DayRow,
    Failure,
    HourCell,
    HourState,
    LeftSet,
    Link,
    LinkChange,
    LinkRun,
    LinkShare,
    Span,
    SpeakerReport,
    TimeSpent,
    coarser_runs,
    leading_link,
    whole_minutes,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from datetime import tzinfo

    from .wifi_pace import PacedReading
    from .wifi_report import DayWindow, Reading

__all__ = ["RUNS_KEPT", "FoldRules", "SignalTally", "fold_speaker", "ranked"]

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
#: Shown for a speaker whose name and device id are both nothing a reader could see.
_UNNAMED = "unnamed speaker"
#: Room for the changed host key's whole fix sentence, which has to stay pasteable.
_ERROR_CHARS = 400


@dataclass(frozen=True, slots=True, kw_only=True)
class FoldRules:
    """What the fold needs besides the samples.

    Attributes:
        windows: The days to report, oldest first, one after the other.
        interval_s: Seconds between two samples by today's setting; samples taken at another one
            say so themselves (:func:`.wifi_pace.paced`).
        tz: The zone times are shown in; ``None`` for the host's own.
        unknown_minutes: The unknown minutes from which that is a day's trouble.
    """

    windows: tuple[DayWindow, ...]
    interval_s: int
    tz: tzinfo | None
    unknown_minutes: int = UNKNOWN_TROUBLE_MIN


class SignalTally:
    """The signal readings of a stretch of time, as a count per dBm value: its size never grows.

    Attributes:
        weakest: The weakest reading; ``None`` before the first.
        strongest: The strongest reading; ``None`` before the first.
    """

    __slots__ = ("_counts", "_total", "strongest", "weakest")

    def __init__(self) -> None:
        """Start without a reading."""
        self._counts = [0] * (_STRONGEST_DBM - _WEAKEST_DBM + 1)
        self._total = 0
        self.weakest: int | None = None
        self.strongest: int | None = None

    def add(self, dbm: int) -> None:
        """Count one reading; one outside the range counts at the nearer end."""
        clamped = min(max(dbm, _WEAKEST_DBM), _STRONGEST_DBM)
        self._counts[clamped - _WEAKEST_DBM] += 1
        self._total += 1
        self.weakest = clamped if self.weakest is None else min(self.weakest, clamped)
        self.strongest = clamped if self.strongest is None else max(self.strongest, clamped)

    def median(self) -> int | None:
        """The middle reading, the weaker of the two middle ones for an even count."""
        if self._total == 0:
            return None
        middle = (self._total + 1) // 2
        return next(dbm for dbm, seen in enumerate(accumulate(self._counts), start=_WEAKEST_DBM) if seen >= middle)


class _Spans:
    """Runs of bad samples, hits at most ``gap_s`` or one interval apart joined; the first few kept."""

    __slots__ = ("_gap_s", "_open", "count", "kept")

    def __init__(self, gap_s: int) -> None:
        self._gap_s = gap_s
        self._open: _Run | None = None
        self.count = 0
        self.kept: list[_Run] = []

    def add(self, ts: int, stands_s: int, *, lost: bool) -> None:
        run = self._open
        if run is None or ts - run.last > max(self._gap_s, run.last_stands_s):
            self.close()
            self.count += 1
            run = self._open = _Run(ts)
        run.last, run.last_stands_s = ts, stands_s
        state = HourState.LOST if lost else HourState.SILENT
        run.samples[state] += 1
        run.seconds[state] += stands_s

    def close(self) -> None:
        """Keep the open run, while there is room for it."""
        if self._open is not None and len(self.kept) < _KEPT_PER_DAY:
            self.kept.append(self._open)
        self._open = None


@dataclass(slots=True)
class _Run:
    start: int
    last: int = 0
    last_stands_s: int = 0
    samples: Counter[HourState] = field(default_factory=Counter[HourState])
    seconds: Counter[HourState] = field(default_factory=Counter[HourState])


@dataclass(slots=True)
class _Hour:
    states: set[HourState] = field(default_factory=set[HourState])
    signal: SignalTally = field(default_factory=SignalTally)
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
        self._seconds: Counter[HourState] = Counter()
        self._missed = 0
        self._intervals: set[int] = set()
        self._signal = SignalTally()
        self._links: Counter[Link] = Counter()
        self._lost = _Spans(_SPAN_GAP_S)
        self._silent = _Spans(_SPAN_GAP_S)
        self._spells = _Spans(_SPELL_GAP_S)
        self._changes: list[LinkChange] = []
        self._change_count = 0
        self._last_change = 0
        self._tx_failed = self._resets = 0
        self._off_wifi_ts: int | None = None
        self._failures: dict[HourState, Failure] = {}

    def missed(self, seconds: int, *, interval_s: int) -> None:
        """Count a stretch without samples, at the interval they should have come at."""
        self._seconds[HourState.NO_SAMPLES] += seconds
        self._missed += seconds // interval_s
        self._intervals.add(interval_s)

    def add(self, sample: PacedReading, *, link: Link | None) -> None:
        reading = sample.reading
        self._open_hour(reading.ts)
        state = reading.state
        self._counts[state] += 1
        self._seconds[state] += sample.stands_s
        self._intervals.add(sample.interval_s)
        self._hour.states.add(state)
        # A signal beside "on no network" is one of the connection it just lost.
        if reading.signal_dbm is not None and state is not HourState.OFF_WIFI:
            self._hour.signal.add(reading.signal_dbm)
            self._signal.add(reading.signal_dbm)
        if link is not None:
            self._hour.links[link] += 1
            self._links[link] += 1
        self._note_trouble(reading, state, sample.stands_s)

    def _note_trouble(self, reading: Reading, state: HourState, stands_s: int) -> None:
        if state is HourState.LOST:
            self._lost.add(reading.ts, stands_s, lost=True)
            self._spells.add(reading.ts, stands_s, lost=True)
        elif state is HourState.SILENT:
            self._silent.add(reading.ts, stands_s, lost=False)
            self._spells.add(reading.ts, stands_s, lost=False)
        elif state is HourState.OFF_WIFI and self._off_wifi_ts is None:
            self._off_wifi_ts = reading.ts
        elif state in (HourState.NO_LOGIN, HourState.CHECK_FAILED) and state not in self._failures:
            said = clip(strip_control_characters(reading.error or ""), _ERROR_CHARS) or reading.outcome.value
            self._failures[state] = Failure(state=state, ts=reading.ts, at=self._clock(reading.ts), error=said)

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
                ts=run.start,
                start=self._clock(run.start),
                end=self._clock(run.last),
                minutes=whole_minutes(run.last - run.start + run.last_stands_s),
                lost=run.samples[HourState.LOST],
                silent=run.samples[HourState.SILENT],
                time=TimeSpent(lost=run.seconds[HourState.LOST], silent=run.seconds[HourState.SILENT]),
            )
            for run in spans.kept
        )

    def row(self) -> DayRow:
        while len(self._cells) < self._window.hours:
            self._close_hour()
        off_wifi_ts = self._off_wifi_ts
        return DayRow(
            window=self._window,
            cells=tuple(self._cells),
            samples=self._counts.total(),
            expected=self._counts.total() + self._missed,
            intervals_s=tuple(sorted(self._intervals)),
            time=TimeSpent(
                lost=self._seconds[HourState.LOST],
                silent=self._seconds[HourState.SILENT],
                off_wifi=self._seconds[HourState.OFF_WIFI],
                no_login=self._seconds[HourState.NO_LOGIN],
                check_failed=self._seconds[HourState.CHECK_FAILED],
                missing=self._seconds[HourState.NO_SAMPLES],
            ),
            lost=self._counts[HourState.LOST],
            silent=self._counts[HourState.SILENT],
            off_wifi=self._counts[HourState.OFF_WIFI],
            no_login=self._counts[HourState.NO_LOGIN],
            check_failed=self._counts[HourState.CHECK_FAILED],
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
            off_wifi_at="" if off_wifi_ts is None else self._clock(off_wifi_ts),
            off_wifi_ts=off_wifi_ts or 0,
            failures=tuple(self._failures.values()),
            unknown_limit_min=self._rules.unknown_minutes,
        )


class _Runs:
    """The stretches of one radio over the window; dropped once there are too many.

    Only a sample that tells the radio counts: one that names it, or one without Wi-Fi or on
    no network, from which on the speaker is on none. The time between two of them stays with the
    radio before when it is short, whatever the samples in it were; past :data:`_LINK_HELD_S` no radio is known for it.

    The time on each radio and the radio of each hour are kept beside the stretches and stay whole
    when those are dropped: the fold tells few radios apart, and a window has few hours.
    """

    def __init__(self, rules: FoldRules) -> None:
        self._held_s = _LINK_HELD_S
        self._window_start = rules.windows[0].start
        self._until = self._window_start
        self._end = rules.windows[-1].end
        self._link: Link | None = None
        self._told_until = self._until
        self._runs: list[LinkRun] = []
        self._time: Counter[Link] = Counter()
        self._hour_ends = _hour_ends(rules.windows)
        self._hour_end = next(self._hour_ends)
        self._hour: Counter[Link | None] = Counter()
        self._hourly: list[Link | None] = []
        self._pending: set[HourState] = set()
        self._unknown: set[HourState] = set()
        self.overflowed = False

    def tell(self, sample: PacedReading, link: Link | None) -> None:
        """Say which radio a sample found in use; ``None`` for none."""
        self._settle(sample.reading.ts)
        self._link = link
        if link is None:
            self.untold(sample.reading.state, until=sample.reading.ts + sample.stands_s)
        self._told_until = sample.reading.ts + sample.stands_s
        self._held_s = max(_LINK_HELD_S, sample.stands_s)

    def untold(self, state: HourState, *, until: int) -> None:
        """Say what the time up to ``until`` held when it told no radio in use."""
        if until > self._window_start:
            # Whether that time stays with the radio before is known at the next sample that tells one.
            self._pending.add(HourState.OK if state is HourState.SILENT else state)

    def close(self) -> None:
        """Count the time up to the window's end."""
        self._settle(self._end)

    def _settle(self, ts: int) -> None:
        if ts - self._told_until > self._held_s:
            self._credit(self._told_until)
            self._link = None
        self._credit(ts)
        if self._link is None:
            self._unknown |= self._pending
        self._pending.clear()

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

    def unknown(self) -> tuple[HourState, ...]:
        return tuple(state for state in HourState if state in self._unknown)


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
        self._covered = rules.windows[0].start
        self._interval_s: int | None = None
        self._before: PacedReading | None = None
        self.latest: Reading | None = None

    def add(self, sample: PacedReading) -> None:
        """Count a sample of the window; of those before it, the last one says what came before."""
        if sample.reading.ts < self._rules.windows[0].start:
            self._before = sample
            return
        if self._before is not None:
            self._count(self._before, inside=False)
            self._before = None
        self._count(sample, inside=True)

    def _count(self, sample: PacedReading, *, inside: bool) -> None:
        reading = sample.reading
        if inside:
            # Before the first sample, the interval is the one that sample came at.
            self._open_day(reading.ts, interval_s=self._interval_s or sample.interval_s)
            self.latest = reading
        self._covered = max(self._covered, reading.ts + sample.stands_s)
        self._interval_s = sample.interval_s
        offline = reading.state in (HourState.LOST, HourState.OFF_WIFI)
        link = None if offline else self._told_apart(reading.link)
        if link is not None or offline:
            self._runs.tell(sample, link)
        else:
            self._runs.untold(reading.state, until=reading.ts + sample.stands_s)
        if inside:
            self._day.add(sample, link=link)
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

    def _open_day(self, ts: int, *, interval_s: int) -> None:
        """Close the days before the one ``ts`` is in, and count what no sample covers up to it."""
        while ts >= (end := self._rules.windows[len(self._rows)].end):
            self._miss(end, interval_s=interval_s)
            self._rows.append(self._day.row())
            self._day = _Day(self._rules.windows[len(self._rows)], self._rules)
        self._miss(ts, interval_s=interval_s)

    def _miss(self, until: int, *, interval_s: int) -> None:
        if until > self._covered:
            self._day.missed(until - self._covered, interval_s=interval_s)
            self._runs.untold(HourState.NO_SAMPLES, until=until)
            self._covered = until

    def report(self, device_id: str) -> SpeakerReport | None:
        if self.latest is None:
            return None
        interval_s = self._interval_s or self._rules.interval_s
        self._open_day(self._rules.windows[-1].start, interval_s=interval_s)
        self._miss(self._rules.windows[-1].end, interval_s=interval_s)
        self._rows.append(self._day.row())
        self._runs.close()
        report = SpeakerReport(
            device_id=device_id,
            name=_shown_name(self.latest.name, device_id),
            address=self.latest.ip,
            days=tuple(self._rows),
            runs=self._runs.told(),
            radio_time=self._runs.radio_time(),
            hourly=self._runs.hourly(),
            radio_unknown=self._runs.unknown(),
        )
        # The kept runs end where the fold gave up: only the hours cover the whole window.
        return replace(report, runs=coarser_runs(report, limit=RUNS_KEPT)) if self._runs.overflowed else report


def _shown_name(name: str, device_id: str) -> str:
    """What the report calls a speaker: one clean line, never empty.

    Both come from the speaker itself, so the id that stands in for a missing name is no cleaner
    than the name was.

    Examples:
        >>> _shown_name(" Kitchen", "F0F000000001"), _shown_name("\\u200b", "F0F0\\n00000001")
        ('Kitchen', 'F0F000000001')
        >>> _shown_name("", "\\n")
        'unnamed speaker'
    """
    lines = (strip_control_characters(said).strip() for said in (name, device_id))
    return clip(next(filter(None, lines), _UNNAMED), _NAME_CHARS)


def fold_speaker(
    device_id: str, readings: Iterable[Reading], *, rules: FoldRules, in_set: bool = True
) -> SpeakerReport | None:
    """Fold one speaker's samples into its part of the report.

    Args:
        device_id: The speaker.
        readings: Its samples, oldest first, from ``LOOK_BACK_S`` before the first window to
            ``LOOK_AHEAD_S`` after the last. Those outside tell the interval of those inside, and
            the last one before says what came before: its radio and its transmit counter.
        rules: The days, the interval and the zone.
        in_set: Whether it is in the Wi-Fi set now. One that is not, and has no sample after the
            window, is told as no longer measured.

    Returns:
        The speaker's report, or ``None`` when no sample lies in the window.

    Examples:
        >>> from datetime import UTC, date
        >>> from .wifi import SshOutcome
        >>> from .wifi_report import Link, Reading, day_windows
        >>> rules = FoldRules(windows=day_windows(date(1970, 1, 1), days=1, tz=UTC), interval_s=60, tz=UTC)
        >>> lost = Reading(
        ...     ts=60, name="A", ip="192.0.2.1", reachable=False, outcome=SshOutcome.LOST, connected=None,
        ...     link=None, signal_dbm=None, tx_failed=None, error=None,
        ... )  # fmt: skip
        >>> report = fold_speaker("F0F000000001", [lost], rules=rules)
        >>> report.last_day.lost, report.last_day.lost_spans[0].start, report.last_day.expected
        (1, '00:01', 1440)
    """
    fold = _SpeakerFold(rules)
    for sample in paced(readings, usual_s=rules.interval_s):
        if sample.reading.ts >= rules.windows[-1].end:
            # Measured beyond the window: whenever it left, it was not in these days.
            in_set = True
            break
        fold.add(sample)
    report = fold.report(device_id)
    if report is None or fold.latest is None or in_set:
        return report
    last = fold.latest.ts
    return replace(report, left=LeftSet(last, datetime.fromtimestamp(last, tz=rules.tz).date()))


def ranked(speakers: Sequence[SpeakerReport]) -> tuple[SpeakerReport, ...]:
    """The speakers in the order a reader should meet them, by their last day.

    One no longer measured comes after all others, whatever its last day held. Of the rest, most
    minutes without Wi-Fi first; then the longest silence, when it was long enough to be trouble;
    then the day least is known of, when that is most of it, one without a sample before the
    others; then the longest time on no network, when it was long enough; then the most unknown time,
    when it reached the limit; then a speaker with no signal reading; then the weaker signal, then
    by name.

    Args:
        speakers: The speakers.
    """
    return tuple(sorted(speakers, key=_rank))


def _rank(speaker: SpeakerReport) -> tuple[bool, int, int, int, bool, int, int, bool, int, str, str]:
    day = speaker.last_day
    return (
        speaker.left is not None,
        -day.time.lost,
        -day.time.silent if day.silent_for_long else 0,
        -day.time.unknown if day.mostly_unknown else 0,
        day.samples > 0,
        -day.time.off_wifi if day.off_wifi_for_long else 0,
        -day.time.unknown if day.too_unknown else 0,
        day.median_dbm is not None,
        day.median_dbm or 0,
        speaker.name,
        speaker.device_id,
    )
