"""``mail-preview``'s Wi-Fi reports: made-up readings, folded and composed by the report's own code.

Two reports: the usual one, a week in which three of four speakers show another kind of trouble
each, and the worst case, eight speakers with every state an hour can have, long names and one day
of more events than a report tells.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from ..domain.wifi import HOUR_S, SshOutcome
from ..domain.wifi_fold import FoldRules, fold_speaker, ranked
from ..domain.wifi_report import Link, Reading, SignalLimits, WifiReport, day_windows
from ..domain.wifi_report_window import yesterday

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from datetime import tzinfo

__all__ = ["usual_report", "worst_report"]

_DAYS: Final = 7
_DAY_HOURS: Final = 24
_MORNING: Final = range(8, 12)
_AFTERNOON: Final = range(13, 17)
_EVENING: Final = range(20, 21)
#: Coarser than a site's: a preview shows the same page from fewer readings.
_INTERVAL_S: Final = 120
_HALL_5: Final = Link("00:00:5e:00:53:1c", 5300)
_HALL_2: Final = Link("00:00:5e:00:53:1e", 2437)
_ATTIC_5: Final = Link("00:00:5e:00:53:6c", 5500)
#: The last radio has no name, so the page shows how that reads.
_NAMES: Final = {_HALL_5.bssid: "ap-hall", _HALL_2.bssid: "ap-hall"}
_LOGIN_ERROR: Final = "ssh: connect to host 192.0.2.5 port 22: Connection refused"
_CHECK_ERROR: Final = "sh: iw: not found"


@dataclass(frozen=True, slots=True)
class _Hour:
    """One hour of one speaker of a preview: which one it is, and its seconds from the window's start."""

    speaker: int
    index: int

    @property
    def clock(self) -> int:
        """The hour of the day, counted from the window's first midnight."""
        return self.index % _DAY_HOURS

    @property
    def last_day(self) -> bool:
        """Whether it lies in the day the report is for."""
        return self.index >= (_DAYS - 1) * _DAY_HOURS


def usual_report(speakers: Sequence[tuple[str, str]], *, site: str, now: int, tz: tzinfo | None) -> WifiReport:
    """A week of a few speakers: a dropout, changes of access point, one well, one that did not answer.

    Args:
        speakers: Each speaker's device id and name.
        site: The site's name.
        now: Epoch seconds; the report is for the day before.
        tz: The zone the days are cut in.
    """
    return _report(speakers, _usual, site=site, now=now, tz=tz)


def worst_report(speakers: Sequence[tuple[str, str]], *, site: str, now: int, tz: tzinfo | None) -> WifiReport:
    """A week in which every speaker has every kind of trouble; see :func:`usual_report` for the arguments."""
    return _report(speakers, _worst, site=site, now=now, tz=tz)


def _report(
    speakers: Sequence[tuple[str, str]],
    trouble: Callable[[_Hour, int, Reading], Reading | None],
    *,
    site: str,
    now: int,
    tz: tzinfo | None,
) -> WifiReport:
    windows = day_windows(yesterday(now, tz=tz), days=_DAYS, tz=tz)
    rules = FoldRules(windows=windows, interval_s=_INTERVAL_S, tz=tz)

    def readings(speaker: int, name: str) -> Iterator[Reading]:
        for ts in range(windows[0].start, windows[-1].end, _INTERVAL_S):
            passed = ts - windows[0].start
            seen = trouble(_Hour(speaker, passed // HOUR_S), passed % HOUR_S // 60, _well(ts, speaker, name))
            if seen is not None:
                yield seen

    folded = [
        fold_speaker(device_id, readings(speaker, name), rules=rules)
        for speaker, (device_id, name) in enumerate(speakers)
    ]
    return WifiReport(
        site=site,
        interval_s=_INTERVAL_S,
        limits=SignalLimits(),
        windows=windows,
        speakers=ranked([speaker for speaker in folded if speaker is not None]),
        access_points=_NAMES,
    )


def _well(ts: int, speaker: int, name: str) -> Reading:
    # Signals that wander over the day the way a room's do, another way for each speaker.
    hour = ts // HOUR_S
    return Reading(
        ts=ts,
        name=name,
        ip=f"192.0.2.{speaker + 1}",
        reachable=True,
        outcome=SshOutcome.OK,
        connected=True,
        link=(_HALL_5, _HALL_2)[speaker % 2],
        signal_dbm=-58 - 4 * (speaker % 4) - (hour * (speaker + 3)) % 7,
        tx_failed=hour,
        error=None,
    )


def _usual(hour: _Hour, minute: int, well: Reading) -> Reading | None:
    match hour.speaker % 4:
        case 0 if hour.last_day and hour.clock in _EVENING and minute in range(12):
            return _lost(well)
        case 1 if hour.clock in _MORNING and hour.index // _DAY_HOURS % 2 == 0:
            return replace(well, link=_ATTIC_5)
        case 3 if hour.last_day and hour.clock in _AFTERNOON:
            return replace(well, reachable=False)
        case _:
            return well


def _worst(hour: _Hour, minute: int, well: Reading) -> Reading | None:
    moved = replace(well, link=(_HALL_5, _HALL_2, _ATTIC_5)[(hour.index // 3 + hour.speaker) % 3])
    if hour.speaker == 0 and hour.last_day and minute in range(4):
        # A dropout in every hour of the day: more events than a report tells.
        return _lost(well)
    minutes, trouble = _worst_trouble((hour.index * 5 + hour.speaker) % 11, well, moved)
    return trouble if minute in range(minutes) else moved


def _worst_trouble(kind: int, well: Reading, moved: Reading) -> tuple[int, Reading | None]:
    """How many minutes of an hour one kind of trouble lasts, and what a sample then says."""
    minutes, trouble = 60, None
    match kind:
        case 0 | 1:
            minutes, trouble = 25, _lost(well)
        case 2:
            minutes, trouble = 10, replace(moved, reachable=False)
        case 3:
            trouble = replace(_lost(well), outcome=SshOutcome.REFUSED, error=_LOGIN_ERROR)
        case 4:
            pass  # Not taken at all.
        case 5:
            minutes, trouble = 20, replace(well, connected=False, link=None, signal_dbm=None)
        case 6:
            trouble = replace(_lost(well), outcome=SshOutcome.UNUSABLE, reachable=True, error=_CHECK_ERROR)
        case _:
            minutes = 0
    return minutes, trouble


def _lost(well: Reading) -> Reading:
    return replace(
        well, reachable=False, outcome=SshOutcome.LOST, connected=None, link=None, signal_dbm=None, tx_failed=None
    )
