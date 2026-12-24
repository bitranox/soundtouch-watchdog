"""Made-up readings for the tests of the daily Wi-Fi report."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_fold import FoldRules, fold_speaker
from soundtouch_watchdog.domain.wifi_report import Link, Reading, SpeakerReport, day_windows

if TYPE_CHECKING:
    from collections.abc import Iterable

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
        "link": HALL_5,
        "signal_dbm": -60,
        "tx_failed": None,
        "error": None,
    }
    return Reading(**{**fields, **changed})


def lost(ts: int) -> Reading:
    """A minute without Wi-Fi."""
    return reading(ts, reachable=False, outcome=SshOutcome.LOST, link=None, signal_dbm=None)


def silent(ts: int) -> Reading:
    """A minute on Wi-Fi without an answer."""
    return reading(ts, reachable=False)


def rules(*, last: date = DAY, days: int = 1, interval_s: int = 60) -> FoldRules:
    """The fold's rules for ``days`` days in Vienna."""
    return FoldRules(windows=day_windows(last, days=days, tz=VIENNA), interval_s=interval_s, tz=VIENNA)


def folded(readings: Iterable[Reading], **kwargs: Any) -> SpeakerReport:
    """The report of a speaker that has samples."""
    report = fold_speaker(SPEAKER, readings, rules=rules(**kwargs))
    assert report is not None
    return report
