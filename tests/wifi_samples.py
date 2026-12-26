"""Made-up readings for the tests of the daily Wi-Fi report."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_fold import FoldRules, fold_speaker, ranked
from soundtouch_watchdog.domain.wifi_report import (
    Link,
    Reading,
    SignalLimits,
    SpeakerReport,
    WifiReport,
    day_windows,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence

VIENNA = ZoneInfo("Europe/Vienna")
DAY = date(2026, 12, 4)
SPEAKER = "F0F000000001"
HALL_5 = Link("00:00:5e:00:53:1c", 5300)
HALL_2 = Link("00:00:5e:00:53:1e", 2437)
ATTIC_5 = Link("00:00:5e:00:53:1f", 5300)


def at(clock: str, day: date = DAY) -> int:
    """Epoch seconds of a local "HH:MM" of ``day``."""
    hour, minute = clock.split(":")
    return int(datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=VIENNA).timestamp())


def reading(ts: int, **changed: Any) -> Reading:
    """A good reading at ``ts`` on the hall's 5 GHz radio, with some fields changed."""
    fields: dict[str, Any] = {
        "ts": ts,
        "name": "Speaker A",
        "ip": "192.0.2.21",
        "reachable": True,
        "outcome": SshOutcome.OK,
        "connected": True,
        "link": HALL_5,
        "signal_dbm": -60,
        "tx_failed": None,
        "error": None,
    }
    return Reading(**{**fields, **changed})


def lost(ts: int) -> Reading:
    """A minute without Wi-Fi."""
    return reading(ts, reachable=False, outcome=SshOutcome.LOST, connected=None, link=None, signal_dbm=None)


def refused(ts: int) -> Reading:
    """A minute whose login failed."""
    return reading(ts, outcome=SshOutcome.REFUSED, connected=None, link=None, signal_dbm=None, error="login refused")


def check_failed(ts: int) -> Reading:
    """A minute whose check brought no usable answer, for another reason than a refused login."""
    changed: dict[str, Any] = {"connected": None, "link": None, "signal_dbm": None, "error": "sh: iw: not found"}
    return reading(ts, outcome=SshOutcome.UNUSABLE, **changed)


def off_wifi(ts: int) -> Reading:
    """A minute the speaker answered, and said its radio is on no network."""
    return reading(ts, connected=False, link=None, signal_dbm=None)


def silent(ts: int) -> Reading:
    """A minute on Wi-Fi without an answer."""
    return reading(ts, reachable=False)


def filled(readings: Iterable[Reading], *, last: date = DAY, days: int = 1, every_s: int = 60) -> Iterator[Reading]:
    """``readings``, and a good one like the first of them in every other round of the days."""
    seen = {each.ts: each for each in readings}
    like = next(iter(seen.values()))
    windows = day_windows(last, days=days, tz=VIENNA)
    grid = range(windows[0].start, windows[-1].end, every_s)
    well = replace(like, reachable=True, outcome=SshOutcome.OK, connected=True, link=like.link or HALL_5, error=None)
    for ts in sorted({*grid, *seen}):
        yield seen.get(ts) or replace(well, ts=ts, signal_dbm=-60 if like.signal_dbm is None else like.signal_dbm)


def rules(*, last: date = DAY, days: int = 1, interval_s: int = 60, unknown_minutes: int = 120) -> FoldRules:
    """The fold's rules for ``days`` days in Vienna."""
    windows = day_windows(last, days=days, tz=VIENNA)
    return FoldRules(windows=windows, interval_s=interval_s, tz=VIENNA, unknown_minutes=unknown_minutes)


def folded(readings: Iterable[Reading], **kwargs: Any) -> SpeakerReport:
    """The report of a speaker that has samples."""
    report = fold_speaker(SPEAKER, readings, rules=rules(**kwargs))
    assert report is not None
    return report


def report_of(
    speakers: Mapping[str, Iterable[Reading]], *, last: date = DAY, days: int = 1, **changed: Any
) -> WifiReport:
    """The report of the speakers named by their ids, those without a sample left out."""
    ruled = rules(last=last, days=days, interval_s=changed.get("interval_s", 60))
    rows = [fold_speaker(device, seen, rules=ruled) for device, seen in speakers.items()]
    fields: dict[str, Any] = {
        "site": "home",
        "interval_s": 60,
        "limits": SignalLimits(),
        "windows": day_windows(last, days=days, tz=VIENNA),
        "speakers": ranked([row for row in rows if row is not None]),
    }
    return WifiReport(**{**fields, **changed})


@dataclass
class StoredSamples:
    """The stored samples as the report reads them, from memory.

    Attributes:
        speakers: Each speaker's readings, oldest first.
        refuses: What every open raises; ``None`` opens.
        on_open: Called at each open, for a test that looks at that moment.
        opened: How often it was opened.
        is_open: Whether a reader is open now.
        read: The bounds of each read, in order.
        in_set: The speakers in the Wi-Fi set; ``None`` for every one with readings.
    """

    speakers: Mapping[str, Sequence[Reading]] = field(default_factory=dict[str, "Sequence[Reading]"])
    refuses: Exception | None = None
    on_open: Callable[[], None] | None = None
    opened: int = 0
    is_open: bool = False
    read: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])
    in_set: tuple[str, ...] | None = None

    @contextmanager
    def __call__(self) -> Generator[StoredSamples]:
        """Open them for one report."""
        self.opened += 1
        if self.on_open is not None:
            self.on_open()
        if self.refuses is not None:
            raise self.refuses
        self.is_open = True
        try:
            yield self
        finally:
            self.is_open = False

    def device_ids(self) -> tuple[str, ...]:
        """The speakers that have samples."""
        return tuple(self.speakers)

    def wifi_set_ids(self) -> frozenset[str]:
        """The speakers sampling measures now."""
        return frozenset(self.speakers if self.in_set is None else self.in_set)

    def readings(self, device_id: str, *, since: int, until: int) -> Iterator[Reading]:
        """One speaker's readings in the bounds."""
        self.read.append((since, until))
        return (seen for seen in self.speakers.get(device_id, ()) if since <= seen.ts < until)


def _die(sides: int, *throw: int) -> int:
    """A number below ``sides`` that looks random and is the same in every run."""
    return int.from_bytes(sha256(repr(throw).encode()).digest()[:4]) % sides


def troubled(speaker: int, *, trouble: int, days: int = 7, every_s: int = 300) -> Iterator[Reading]:
    """Days in which ``trouble`` per cent of the hours hold a dropout, a silence, a move, a refused login or nothing."""
    windows = day_windows(DAY, days=days, tz=VIENNA)
    links = [HALL_5, HALL_2, ATTIC_5, Link(f"00:00:5e:00:53:{speaker:02x}", 5180)]
    name, link = f"Speaker {speaker} beside the long shelf", links[speaker % 3]
    for hour in range(windows[0].start, windows[-1].end, 3600):
        what = _die(5, speaker, hour, 1) if _die(100, speaker, hour, 2) < trouble else 5
        link = links[_die(4, speaker, hour, 3)] if what == 2 else link
        for ts in range(hour, hour + 3600, every_s):
            dbm = -58 - speaker - _die(5, speaker, hour // 21600, 4) - _die(4, speaker, ts, 5)
            seen = reading(ts, name=name, link=link, signal_dbm=dbm)
            if what == 0 and ts < hour + 1200:
                yield replace(lost(ts), name=name)
            elif what == 1 and ts % 1800 == 0:
                yield replace(seen, reachable=False)
            elif what == 3:
                fix = f"the host key changed; run: ssh-keygen -f /var/lib/x/known_hosts -R 192.0.2.{speaker}"
                yield replace(seen, outcome=SshOutcome.HOSTKEY, connected=None, link=None, signal_dbm=None, error=fix)
            elif what != 4:
                yield seen


def troubled_report(speakers: Iterable[int], *, trouble: int, days: int = 7, **changed: Any) -> WifiReport:
    """The report of ``speakers`` with that much trouble."""
    seen = {f"F0F0000000{index:02d}": troubled(index, trouble=trouble, days=days) for index in speakers}
    return report_of(seen, days=days, **changed)
