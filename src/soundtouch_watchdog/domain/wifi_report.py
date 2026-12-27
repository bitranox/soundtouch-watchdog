"""The daily Wi-Fi report as data: what one speaker's link did, day by day and hour by hour.

The fold (:mod:`.wifi_fold`) builds these records from the stored samples; the plain text
(:mod:`.wifi_report_text`) and the HTML mail render the same records, so the two cannot tell
different stories. Every list in a record is capped where it is built and carries the count of what
was left out, so a record's size depends on speakers and days alone, never on samples or events.

Pure: no I/O, no clock.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from itertools import dropwhile, islice
from types import MappingProxyType
from typing import TYPE_CHECKING

from .spoken import ENGLISH, Words
from .wifi import HOUR_S, SshOutcome, link_key

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import tzinfo

__all__ = [
    "LONG_SILENCE_MIN",
    "LONG_UNKNOWN_MIN",
    "OTHER_LINKS",
    "UNKNOWN_TROUBLE_MIN",
    "UNNAMED_SPEAKER",
    "DayRow",
    "DayWindow",
    "Failure",
    "HourCell",
    "HourState",
    "LeftSet",
    "Link",
    "LinkChange",
    "LinkRun",
    "LinkShare",
    "Reading",
    "SignalLevel",
    "SignalLimits",
    "Span",
    "SpeakerReport",
    "TimeSpent",
    "WifiReport",
    "by_clock_hour",
    "coarser_runs",
    "day_windows",
    "leading_link",
    "radio_link",
    "whole_minutes",
]

#: Minutes without an answer, or answering while on no Wi-Fi, from which that is a day's trouble,
#: about 1% of it. A healthy speaker misses a few minutes a day (it starts anew, or a check comes at
#: a bad moment).
LONG_SILENCE_MIN = 15
#: Minutes of a day nothing is known of, from which the report's figures say so, about 1% of it. An
#: update of the watchdog or one slow round costs a healthy site a few, which would be noise in
#: every subject.
LONG_UNKNOWN_MIN = 15
#: The default of the minutes a day may be unknown before that is its trouble. A site's normal day has
#: a few and a restart of its host an hour at most; a failure that lasts for hours has to be told.
UNKNOWN_TROUBLE_MIN = 120

_CLOCK_HOURS = 24
#: The MHz a band's channel numbers count from, by the lowest frequency of the band.
_BANDS = ((5950, 5950, "6 GHz"), (4900, 5000, "5 GHz"), (0, 2407, "2.4 GHz"))
_CHANNEL_14_MHZ = 2484
_CHANNEL_WIDTH_MHZ = 5
#: How many hours one step of a coarser lane covers, tried in this order.
_COARSER_HOURS = (1, 2, 3, 4, 6, 8, 12, 24)


class SignalLevel(StrEnum):
    """How good a signal is, in words; the best first."""

    GOOD = "good"
    FAIR = "fair"
    WEAK = "weak"
    VERY_WEAK = "very weak"


@dataclass(frozen=True, slots=True, kw_only=True)
class SignalLimits:
    """The weakest reading of each level, in dBm; the settings refuse any other order.

    Attributes:
        good: The weakest good reading.
        fair: The weakest fair reading.
        weak: The weakest weak reading; anything below it is very weak.
    """

    good: int = -65
    fair: int = -70
    weak: int = -76

    def level(self, dbm: int) -> SignalLevel:
        """The level of one reading.

        Examples:
            >>> [SignalLimits().level(dbm).value for dbm in (-65, -66, -76, -77)]
            ['good', 'fair', 'weak', 'very weak']
        """
        if dbm >= self.good:
            return SignalLevel.GOOD
        if dbm >= self.fair:
            return SignalLevel.FAIR
        return SignalLevel.WEAK if dbm >= self.weak else SignalLevel.VERY_WEAK

    def ranges(self) -> tuple[tuple[SignalLevel, str], ...]:
        """Each level with the readings it covers, in words, the best first.

        Examples:
            >>> SignalLimits().ranges()[1][1]
            '-66 to -70'
        """
        return (
            (SignalLevel.GOOD, f"{self.good} or better"),
            (SignalLevel.FAIR, f"{self.good - 1} to {self.fair}"),
            (SignalLevel.WEAK, f"{self.fair - 1} to {self.weak}"),
            (SignalLevel.VERY_WEAK, f"{self.weak - 1} or worse"),
        )


class HourState(StrEnum):
    """The worst thing one hour held, worst first: a cell shows the first of these that happened.

    Attributes:
        LOST: The Wi-Fi link was gone in at least one sample.
        SILENT: The link was up and port 8090 did not answer.
        OFF_WIFI: The login worked and the speaker said its radio is on no network.
        CHANGED: The access point or the channel changed.
        NO_LOGIN: The speaker refused ssh, or its host key changed, so nothing is known of the link.
        CHECK_FAILED: The check brought no usable answer for another reason, with ssh logged in or
            not: a sample does not say which. Nothing is known of the link either.
        OK: Every sample was fine, on one link; the signal may still be missing, when the speaker
            did not say it.
        NO_SAMPLES: Nothing was recorded.
    """

    LOST = "lost"
    SILENT = "silent"
    OFF_WIFI = "not on wi-fi"
    CHANGED = "changed"
    NO_LOGIN = "no login"
    CHECK_FAILED = "check failed"
    OK = "ok"
    NO_SAMPLES = "no samples"


_WORST_FIRST = tuple(HourState)


@dataclass(frozen=True, slots=True, order=True)
class Link:
    """One radio a speaker is linked to: the access point's radio address on one frequency.

    Attributes:
        bssid: The radio address, lower case.
        freq_mhz: The channel's frequency.
    """

    bssid: str
    freq_mhz: int

    @property
    def key(self) -> str:
        """The short name the plain text uses.

        Examples:
            >>> Link("00:00:5e:00:53:1f", 5300).key, OTHER_LINKS.key
            ('1f@5300', 'others')
        """
        return "others" if self == OTHER_LINKS else str(link_key(self.bssid, self.freq_mhz))

    @property
    def channel(self) -> int:
        """The channel number.

        Examples:
            >>> [Link("", mhz).channel for mhz in (2412, 2484, 5300, 5955)]
            [1, 14, 60, 1]
        """
        if self.freq_mhz == _CHANNEL_14_MHZ:
            return 14
        base = next(base for lowest, base, _ in _BANDS if self.freq_mhz >= lowest)
        return (self.freq_mhz - base) // _CHANNEL_WIDTH_MHZ

    @property
    def band(self) -> str:
        """The band in words.

        Examples:
            >>> [Link("", mhz).band for mhz in (2412, 5300, 5955)]
            ['2.4 GHz', '5 GHz', '6 GHz']
        """
        return next(name for lowest, _, name in _BANDS if self.freq_mhz >= lowest)


#: The frequencies a speaker's radio can be on, all three bands with room to spare.
_FREQUENCIES_MHZ = range(2400, 7200)
#: A radio address in lower case. For ``fullmatch``: a ``$`` would let a line end through.
_RADIO_ADDRESS = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")


def radio_link(bssid: str | None, freq_mhz: int | None) -> Link | None:
    """The radio two stored columns name, or ``None`` when they name none.

    Args:
        bssid: The radio address, when the speaker gave one.
        freq_mhz: The frequency, when the speaker gave one.

    Returns:
        The radio; ``None`` when either is missing, the address is not six hex pairs, or the
        frequency is outside the range of the Wi-Fi bands.

    Examples:
        >>> radio_link("00:00:5E:00:53:1F", 5300)
        Link(bssid='00:00:5e:00:53:1f', freq_mhz=5300)
        >>> radio_link("00:00:5E:00:53:1F", 0) is None
        True
    """
    address = (bssid or "").lower()
    if _RADIO_ADDRESS.fullmatch(address) is None or freq_mhz is None or freq_mhz not in _FREQUENCIES_MHZ:
        return None
    return Link(address, freq_mhz)


#: Every link past the number the fold tells apart for one speaker.
OTHER_LINKS = Link("", 0)
#: Shown for a speaker whose name and device id are both nothing a reader could see.
UNNAMED_SPEAKER = "unnamed speaker"


@dataclass(frozen=True, slots=True, kw_only=True)
class Reading:
    """What the report takes from one stored sample.

    Attributes:
        ts: The grid minute, epoch seconds.
        name: The speaker's name at that minute.
        ip: The address probed.
        reachable: Whether port 8090 took a connect.
        outcome: How the ssh call ended.
        connected: Whether the speaker said it is on a network; ``None`` when it was not asked.
        link: The radio, when the sample names both its address and its frequency.
        signal_dbm: The signal level.
        tx_failed: The driver's count of failed transmits since association.
        error: Why the login or the check failed, when one did.
    """

    ts: int
    name: str
    ip: str
    reachable: bool
    outcome: SshOutcome
    connected: bool | None
    link: Link | None
    signal_dbm: int | None
    tx_failed: int | None
    error: str | None

    @property
    def state(self) -> HourState:
        """What this one sample says: a changed link is seen only against the sample before it."""
        if self.outcome == SshOutcome.LOST:
            return HourState.LOST
        if self.outcome == SshOutcome.UNUSABLE:
            return HourState.CHECK_FAILED
        if self.outcome != SshOutcome.OK:
            return HourState.NO_LOGIN
        if self.connected is False:
            # It answered over ssh, so whether port 8090 did as well adds nothing.
            return HourState.OFF_WIFI
        return HourState.OK if self.reachable else HourState.SILENT

    @property
    def on_no_network(self) -> bool:
        """Whether the speaker was on no Wi-Fi network: a radio or signal beside that is not in use."""
        return self.state in (HourState.LOST, HourState.OFF_WIFI)

    @property
    def signal_in_use(self) -> int | None:
        """The signal level, but for "on no network": beside that it is one of the connection just lost."""
        return None if self.state is HourState.OFF_WIFI else self.signal_dbm


@dataclass(frozen=True, slots=True, kw_only=True)
class DayWindow:
    """One local day, or what of it the report covers.

    Attributes:
        day: The local date.
        start: Epoch seconds of its first moment.
        end: Epoch seconds of the first moment after it.
    """

    day: date
    start: int
    end: int

    @property
    def hours(self) -> int:
        """How many hourly cells it has: 23, 24 or 25 for a whole day."""
        return -((self.start - self.end) // HOUR_S)

    @property
    def seconds(self) -> int:
        """How long it is."""
        return self.end - self.start


def _midnight(day: date, tz: tzinfo | None) -> int:
    # With no zone, a naive moment is read in the host's own zone.
    return int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp())


def day_windows(last: date, *, days: int, tz: tzinfo | None) -> tuple[DayWindow, ...]:
    """The ``days`` complete local days up to and including ``last``, oldest first.

    Args:
        last: The last day.
        days: How many days.
        tz: The zone the days are cut in; ``None`` for the host's own.

    Returns:
        One window per day, each as long as that day really was.

    Examples:
        >>> from zoneinfo import ZoneInfo
        >>> [w.hours for w in day_windows(date(2026, 3, 29), days=2, tz=ZoneInfo("Europe/Vienna"))]
        [24, 23]
    """
    dates = [last - timedelta(days=back) for back in range(days - 1, -1, -1)]
    return tuple(
        DayWindow(day=day, start=_midnight(day, tz), end=_midnight(day + timedelta(days=1), tz)) for day in dates
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class HourCell:
    """One hour of one speaker.

    Attributes:
        hour: The local clock hour it starts in, 0 to 23.
        state: The worst thing it held.
        median_dbm: The median signal, the weaker of the two middle readings; ``None`` without one.
        link: The radio named by most of the samples that name one; ``None`` when none does. An
            hour almost wholly lost can have one.
    """

    hour: int
    state: HourState
    median_dbm: int | None = None
    link: Link | None = None


def whole_minutes(seconds: int) -> int:
    """A time in minutes, rounded up so that a single sample never reads as 0.

    Examples:
        >>> whole_minutes(0), whole_minutes(90)
        (0, 2)
    """
    return -(-seconds // 60)


@dataclass(frozen=True, slots=True, kw_only=True)
class TimeSpent:
    """How much of a stretch of time was spent how, in seconds; the rest of it was fine.

    Seconds and not samples, because the interval between two samples is a setting that changes.

    Attributes:
        lost: Without Wi-Fi.
        silent: On Wi-Fi without an answer.
        off_wifi: Answering, but on no Wi-Fi network.
        no_login: With samples whose ssh login failed.
        check_failed: With samples whose check failed for another reason.
        missing: Without samples.
    """

    lost: int = 0
    silent: int = 0
    off_wifi: int = 0
    no_login: int = 0
    check_failed: int = 0
    missing: int = 0

    @property
    def unknown(self) -> int:
        """The time nothing is known of the Wi-Fi."""
        return self.no_login + self.check_failed + self.missing

    def __add__(self, other: TimeSpent) -> TimeSpent:
        """Both together."""
        return TimeSpent(
            lost=self.lost + other.lost,
            silent=self.silent + other.silent,
            off_wifi=self.off_wifi + other.off_wifi,
            no_login=self.no_login + other.no_login,
            check_failed=self.check_failed + other.check_failed,
            missing=self.missing + other.missing,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Span:
    """A run of bad samples of one day, hits a few minutes apart joined.

    Attributes:
        ts: Its first minute, epoch seconds.
        start: Its first minute as local "HH:MM".
        end: Its last hit's minute as local "HH:MM".
        minutes: How long it lasted, both ends included.
        lost: Samples in it without Wi-Fi.
        silent: Samples in it on Wi-Fi without an answer.
        time: The time those samples stand for.
    """

    ts: int
    start: str
    end: str
    minutes: int
    lost: int = 0
    silent: int = 0
    time: TimeSpent = TimeSpent()


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkChange:
    """A speaker moved to another radio.

    Attributes:
        ts: The minute the new radio was first seen, epoch seconds.
        at: That minute as local "HH:MM".
        before: The radio before.
        after: The radio after.
    """

    ts: int
    at: str
    before: Link
    after: Link


@dataclass(frozen=True, slots=True, kw_only=True)
class Failure:
    """The first sample of a day that told nothing of the link, in one of the ways there are.

    Attributes:
        state: Which way: a failed login or a failed check.
        ts: Its minute, epoch seconds.
        at: That minute as local "HH:MM".
        error: Why, in ssh's words; how the call ended when it had none.
    """

    state: HourState
    ts: int
    at: str
    error: str

    @property
    def what(self) -> str:
        """Which way, in English words a report's own :class:`~.spoken.Words` can say."""
        return "no ssh login" if self.state is HourState.NO_LOGIN else "the check failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkShare:
    """How many samples of a day were on one radio."""

    link: Link
    samples: int


@dataclass(frozen=True, slots=True, kw_only=True)
class DayRow:
    """One speaker's local day.

    Attributes:
        window: The day.
        cells: Its hours, from its first moment.
        samples: The samples recorded.
        expected: The samples it should have, at the interval sampling ran at.
        intervals_s: The seconds between two samples that day, ascending; several when it changed.
        time: How the day was spent.
        lost: Samples without Wi-Fi.
        silent: Samples on Wi-Fi without an answer (the text calls them slow).
        off_wifi: Samples that answered and said the radio is on no network.
        no_login: Samples whose ssh login failed.
        check_failed: Samples whose check failed for another reason.
        tx_failed: Failed transmits, summed across counter resets.
        resets: How often that counter started again.
        median_dbm: The day's median signal.
        weakest_dbm: Its weakest reading.
        links: The radios it was on, the most used first.
        lost_spans: The dropouts, at most the fold's cap, first to last.
        lost_span_count: How many dropouts there were in all.
        silent_spans: The spans without an answer, capped the same way.
        silent_span_count: How many of those there were in all.
        spells: Dropouts and missing answers together, joined over a longer gap, capped.
        spell_count: How many spells there were in all.
        changes: The changes of radio, capped.
        change_count: How many changes there were in all.
        last_change_at: The day's last change as local "HH:MM"; empty without one.
        off_wifi_at: The minute of the day's first sample on no network as local "HH:MM"; empty
            without one.
        off_wifi_ts: The same minute, epoch seconds.
        failures: The day's first failed login and its first failed check, those there were.
        unknown_limit_min: The unknown minutes from which so little is known that it is the day's trouble.
    """

    window: DayWindow
    cells: tuple[HourCell, ...]
    samples: int
    expected: int
    intervals_s: tuple[int, ...]
    time: TimeSpent
    lost: int
    silent: int
    off_wifi: int
    no_login: int
    check_failed: int
    tx_failed: int
    resets: int
    median_dbm: int | None
    weakest_dbm: int | None
    links: tuple[LinkShare, ...]
    lost_spans: tuple[Span, ...]
    lost_span_count: int
    silent_spans: tuple[Span, ...]
    silent_span_count: int
    spells: tuple[Span, ...]
    spell_count: int
    changes: tuple[LinkChange, ...]
    change_count: int
    last_change_at: str
    off_wifi_at: str
    off_wifi_ts: int
    failures: tuple[Failure, ...]
    unknown_limit_min: int = UNKNOWN_TROUBLE_MIN

    @property
    def silent_for_long(self) -> bool:
        """Whether it was on Wi-Fi without an answer for so long that it is the day's trouble."""
        return whole_minutes(self.time.silent) >= LONG_SILENCE_MIN

    @property
    def off_wifi_for_long(self) -> bool:
        """Whether it answered on no network for so long that it is the day's trouble."""
        return whole_minutes(self.time.off_wifi) >= LONG_SILENCE_MIN

    @property
    def mostly_unknown(self) -> bool:
        """Whether nothing is known of the Wi-Fi for more than half of the day."""
        return 2 * self.time.unknown > self.window.seconds

    @property
    def too_unknown(self) -> bool:
        """Whether so much of the day is unknown that it cannot count as one that went well.

        From the limit on, and always when it is most of the day, however high the limit is set.
        """
        return self.mostly_unknown or whole_minutes(self.time.unknown) >= self.unknown_limit_min

    @property
    def most_unknown_by(self) -> HourState:
        """What took most of the unknown time: failed logins, failed checks, or samples not taken."""
        spent = {
            HourState.NO_SAMPLES: self.time.missing,
            HourState.NO_LOGIN: self.time.no_login,
            HourState.CHECK_FAILED: self.time.check_failed,
        }
        return max(spent, key=spent.__getitem__)

    @property
    def unknown_for_long(self) -> bool:
        """Whether so much of the day is unknown that its figures have to say so."""
        return whole_minutes(self.time.unknown) >= LONG_UNKNOWN_MIN

    @property
    def seen(self) -> frozenset[HourState]:
        """The states of the day's samples that the report explains only where they occur."""
        counts = {HourState.OFF_WIFI: self.off_wifi, HourState.CHECK_FAILED: self.check_failed}
        return frozenset(state for state, samples in counts.items() if samples)

    @property
    def trouble(self) -> HourState | None:
        """What went wrong that day, the worst of it; ``None`` when only its signal is left to judge."""
        if self.lost:
            return HourState.LOST
        if self.silent_for_long:
            return HourState.SILENT
        if self.mostly_unknown:
            return self.most_unknown_by
        if self.off_wifi_for_long:
            return HourState.OFF_WIFI
        return self.most_unknown_by if self.too_unknown else None

    def fine(self, limits: SignalLimits) -> bool:
        """Whether nothing went wrong and the signal was known and not weak: the badge ``OK``.

        Args:
            limits: The signal levels' limits.
        """
        if self.trouble is not None or self.median_dbm is None:
            return False
        return limits.level(self.median_dbm) not in (SignalLevel.WEAK, SignalLevel.VERY_WEAK)

    def remarks(self) -> tuple[str, ...]:
        """What "lost" and "slow" leave out, in words; nothing for a day that went well."""
        told = [("not on Wi-Fi", self.time.off_wifi)]
        if self.unknown_for_long:
            told += [("no login", self.time.no_login), ("check failed", self.time.check_failed)]
            told.append(("no samples", self.time.missing))
        return tuple(f"{what} {whole_minutes(seconds)} min" for what, seconds in told if seconds)


@dataclass(frozen=True, slots=True)
class LinkRun:
    """A stretch of time on one radio.

    Attributes:
        link: The radio; ``None`` while the speaker had no Wi-Fi or none is known.
        seconds: How long it lasted.
    """

    link: Link | None
    seconds: int


@dataclass(frozen=True, slots=True)
class LeftSet:
    """When a speaker was last measured that is no longer in the Wi-Fi set.

    Attributes:
        ts: Its last sample, epoch seconds.
        day: That sample's local day.
    """

    ts: int
    day: date


@dataclass(frozen=True, slots=True, kw_only=True)
class SpeakerReport:
    """One speaker over the whole window.

    Attributes:
        device_id: Its device id.
        name: What the report calls it: its latest name in the window, cut at 60 characters; its
            device id when it has none, and "unnamed speaker" when that is not readable either.
        address: Its latest address, which says which of this host's networks it is on.
        days: Its days, oldest first; the last one is the day the report is for.
        runs: The radios it was on, in order, covering the window without a gap; hour by hour when
            it changed too often to keep each stretch, which drops a radio that never led an hour.
        radio_time: The whole time on each radio it used, in the order they were first used; exact
            whatever ``runs`` had to leave out. Time without Wi-Fi, and time no radio is known for,
            is on none.
        hourly: The radio of each hour of the window (:func:`leading_link`), one per cell of the
            days; ``None`` where none is known for most of the hour.
        radio_unknown: The states of the time that is on no radio, worst first; ``OK`` for answers
            that named none.
        left: Since when it is no longer measured: put on the cable, excluded or taken off
            the service's device list. ``None`` for a speaker still in the Wi-Fi set, one that is only off included, and
            for one that left after the window.
    """

    device_id: str
    name: str
    address: str
    days: tuple[DayRow, ...]
    runs: tuple[LinkRun, ...]
    radio_time: tuple[LinkRun, ...]
    hourly: tuple[Link | None, ...]
    radio_unknown: tuple[HourState, ...]
    left: LeftSet | None = None

    @property
    def last_day(self) -> DayRow:
        """The day the report is for."""
        return self.days[-1]

    def untold_days(self, settled: date | None) -> tuple[DayRow, ...]:
        """The day the report is for, and the days between it and the last one settled.

        Args:
            settled: The last day settled; ``None`` without one, and then no earlier day counts.

        Returns:
            Those days, oldest first, from the speaker's first sample on: it may not have been there before.
        """
        if settled is None:
            return self.days[-1:]
        earlier = dropwhile(lambda day: not day.samples, self.days[:-1])
        return (*(day for day in earlier if day.window.day > settled), self.last_day)

    @property
    def time(self) -> TimeSpent:
        """How the whole window was spent."""
        return sum((day.time for day in self.days), start=TimeSpent())

    @property
    def change_count(self) -> int:
        """Changes of radio in the whole window."""
        return sum(day.change_count for day in self.days)

    @property
    def links(self) -> tuple[Link, ...]:
        """Every radio it used, in the order they were first used."""
        return tuple(run.link for run in self.radio_time if run.link is not None)


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiReport:
    """The daily report, one block of a mail.

    Attributes:
        site: The site's name.
        interval_s: Seconds between two samples by today's setting; a day says which it had.
        limits: The signal levels' limits.
        speakers: The speakers, the one that needs attention first (:func:`.wifi_fold.ranked`).
        access_points: A name per radio address; a radio without one is shown by its last byte.
        windows: The days covered, oldest first.
        words: What its renderers say it with.
    """

    site: str
    interval_s: int
    limits: SignalLimits
    windows: tuple[DayWindow, ...]
    speakers: tuple[SpeakerReport, ...] = ()
    access_points: Mapping[str, str] = MappingProxyType({})
    words: Words = field(default=ENGLISH, repr=False, hash=False)

    def __post_init__(self) -> None:
        """Freeze the names."""
        object.__setattr__(self, "access_points", MappingProxyType(dict(self.access_points)))

    @property
    def day(self) -> date:
        """The day the report is for: the last one it covers."""
        return self.windows[-1].day

    @property
    def measured(self) -> tuple[SpeakerReport, ...]:
        """The speakers still measured, which the subject and the preview are about."""
        return tuple(speaker for speaker in self.speakers if speaker.left is None)

    @property
    def sampled(self) -> bool:
        """Whether any speaker still measured has a sample on that day."""
        return any(speaker.last_day.samples for speaker in self.measured)

    @property
    def none_measured(self) -> bool:
        """Whether every speaker in the report has left the Wi-Fi set."""
        return bool(self.speakers) and not self.measured

    def tells_of_trouble(self, *, settled: date | None) -> bool:
        """Whether a speaker still measured was not fine on a day nobody was told of, or none was sampled at all.

        Those days are the report's own and the ones before it that are not settled: a dropout whose
        report reached nobody must not go unsaid because the day after it was fine. Speakers that
        left the Wi-Fi set are no trouble, not even when every one of them has.

        Args:
            settled: The last day settled before this report; ``None`` without one, and then only
                the report's own day counts.
        """
        return not self.speakers or any(
            not day.fine(self.limits) for speaker in self.measured for day in speaker.untold_days(settled)
        )

    def has(self, state: HourState) -> bool:
        """Whether an hour of the days covered held a sample of this state.

        Args:
            state: One of the states only some reports have, and explain only then.
        """
        return any(state in day.seen for speaker in self.speakers for day in speaker.days)

    @property
    def intervals_s(self) -> tuple[int, ...]:
        """The seconds between two samples in the days covered, ascending; the setting without one."""
        seen = {seconds for speaker in self.speakers for day in speaker.days for seconds in day.intervals_s}
        return tuple(sorted(seen)) or (self.interval_s,)

    def access_point(self, link: Link) -> str:
        """The name shown for a radio's access point: its name, else ``..`` and its last byte.

        Examples:
            >>> named = {"00:00:5e:00:53:1c": "hall"}
            >>> report = WifiReport(site="", interval_s=60, limits=SignalLimits(), windows=(), access_points=named)
            >>> [report.access_point(Link(bssid, 5300)) for bssid in ("00:00:5e:00:53:1c", "00:00:5e:00:53:1f")]
            ['hall', '..1f']
        """
        return self.access_points.get(link.bssid, f"..{link.bssid[-2:]}")


def by_clock_hour(cells: Sequence[HourCell]) -> tuple[HourCell | None, ...]:
    """A day's cells in 24 columns, one per clock hour, whatever the clock did that day.

    An hour the clock ran through twice becomes one column with its worse state and its weaker
    median; an hour the clock skipped, or one the window leaves out, is ``None``.

    Examples:
        >>> two = [HourCell(hour=2, state=HourState.OK, median_dbm=m) for m in (-60, -70)]
        >>> merged = by_clock_hour(two)
        >>> len(merged), merged[2].median_dbm, merged[3]
        (24, -70, None)
    """
    columns: list[HourCell | None] = [None] * _CLOCK_HOURS
    for cell in cells:
        there = columns[cell.hour]
        columns[cell.hour] = cell if there is None else _merged(there, cell)
    return tuple(columns)


def _merged(first: HourCell, second: HourCell) -> HourCell:
    medians = [cell.median_dbm for cell in (first, second) if cell.median_dbm is not None]
    return HourCell(
        hour=first.hour,
        state=min(first.state, second.state, key=_WORST_FIRST.index),
        median_dbm=min(medians, default=None),
        link=first.link or second.link,
    )


def coarser_runs(speaker: SpeakerReport, *, limit: int) -> tuple[LinkRun, ...]:
    """The speaker's lanes in at most ``limit`` runs, as fine as that allows.

    The runs as the fold kept them when they fit; else the radio that led each hour, or each 2, 3,
    4, 6, 8, 12 or 24 hours, the finest step that fits.

    Args:
        speaker: The speaker.
        limit: The most runs, at least one per day of the window.

    Returns:
        The runs, covering the same time.
    """
    if len(speaker.runs) <= limit:
        return speaker.runs
    runs: tuple[LinkRun, ...] = ()
    for hours in _COARSER_HOURS:
        runs = _hourly_runs(speaker, hours=hours)
        if len(runs) <= limit:
            break
    return runs


def _hourly_runs(speaker: SpeakerReport, *, hours: int) -> tuple[LinkRun, ...]:
    runs: list[LinkRun] = []
    led = iter(speaker.hourly)
    for day in speaker.days:
        links = tuple(islice(led, day.window.hours))
        for first in range(0, len(links), hours):
            began = day.window.start + first * HOUR_S
            seconds = min(day.window.end, began + hours * HOUR_S) - began
            run = LinkRun(leading_link(Counter(links[first : first + hours])), seconds)
            if runs and runs[-1].link == run.link:
                run = LinkRun(run.link, runs.pop().seconds + run.seconds)
            runs.append(run)
    return tuple(runs)


def leading_link(used: Mapping[Link | None, int]) -> Link | None:
    """The radio that stands for a stretch of time.

    Args:
        used: How long each radio was in use, in the order they were first used; the time no radio
            is known for under ``None``.

    Returns:
        The radio used most, the first of equals; ``None`` when none is known for most of the time.

    Examples:
        >>> hall, attic = Link("00:00:5e:00:53:1c", 5300), Link("00:00:5e:00:53:1f", 2412)
        >>> leading_link({hall: 20, attic: 15, None: 25}) == hall, leading_link({hall: 20, None: 40})
        (True, None)
    """
    known = {link: time for link, time in used.items() if link is not None}
    if 2 * sum(known.values()) < sum(used.values()):
        return None
    return max(known, key=known.__getitem__, default=None)
