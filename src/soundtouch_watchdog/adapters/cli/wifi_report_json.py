"""The Wi-Fi report as ``wifi report --json`` prints it: every speaker's days, hours and events."""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

from soundtouch_watchdog.domain.wifi_report import OTHER_LINKS, HourState, whole_minutes

if TYPE_CHECKING:
    from collections.abc import Mapping

    from soundtouch_watchdog.domain.wifi_report import (
        DayRow,
        DayWindow,
        HourCell,
        Link,
        LinkChange,
        Span,
        SpeakerReport,
        WifiReport,
    )

__all__ = ["wifi_report_json"]

#: What the JSON calls an hour's state, as the day's figures spell it. The state's own value is the
#: word the mail shows, which may be reworded without a reader of the JSON noticing.
_STATES: Final[Mapping[HourState, str]] = MappingProxyType(
    {
        HourState.LOST: "lost",
        HourState.SILENT: "not_reachable",
        HourState.OFF_WIFI: "not_on_wifi",
        HourState.CHANGED: "changed",
        HourState.NO_LOGIN: "no_login",
        HourState.CHECK_FAILED: "check_failed",
        HourState.OK: "ok",
        HourState.NO_SAMPLES: "no_samples",
    }
)


def wifi_report_json(report: WifiReport) -> dict[str, Any]:
    """The report's data; a time of day is epoch seconds.

    What counts samples says so in its key; ``minutes`` is a time. ``sample_interval_s`` is today's
    setting, and a day's ``sample_intervals_s`` the ones its samples were taken at.

    Examples:
        >>> from soundtouch_watchdog.domain.wifi_report import SignalLimits, WifiReport
        >>> empty = WifiReport(site="home", interval_s=60, limits=SignalLimits(), windows=())
        >>> wifi_report_json(empty)["speakers"]
        []
    """
    return {
        "site": report.site,
        "sample_interval_s": report.interval_s,
        "days": [_window(window) for window in report.windows],
        "access_points": dict(report.access_points),
        "speakers": [_speaker(speaker) for speaker in report.speakers],
    }


def _window(window: DayWindow) -> dict[str, Any]:
    return {"day": str(window.day), "start": window.start, "end": window.end}


def _speaker(speaker: SpeakerReport) -> dict[str, Any]:
    return {
        "device_id": speaker.device_id,
        "name": speaker.name,
        "not_measured_since": None if speaker.left is None else speaker.left.ts,
        "days": [_day(day) for day in speaker.days],
    }


def _day(day: DayRow) -> dict[str, Any]:
    errors = {failed.state: failed.error for failed in day.failures}
    return {
        "day": str(day.window.day),
        "samples": day.samples,
        "expected": day.expected,
        "sample_intervals_s": list(day.intervals_s),
        "minutes": {
            "lost": whole_minutes(day.time.lost),
            "not_reachable": whole_minutes(day.time.silent),
            "not_on_wifi": whole_minutes(day.time.off_wifi),
            "no_login": whole_minutes(day.time.no_login),
            "check_failed": whole_minutes(day.time.check_failed),
            "no_samples": whole_minutes(day.time.missing),
        },
        "mostly_unknown": day.mostly_unknown,
        "too_unknown": day.too_unknown,
        "lost_samples": day.lost,
        "not_reachable_samples": day.silent,
        "not_on_wifi_samples": day.off_wifi,
        "no_login_samples": day.no_login,
        "check_failed_samples": day.check_failed,
        "tx_failed": day.tx_failed,
        "counter_resets": day.resets,
        "median_dbm": day.median_dbm,
        "weakest_dbm": day.weakest_dbm,
        "links": [{**_link(share.link), "samples": share.samples} for share in day.links],
        "hours": [_cell(cell) for cell in day.cells],
        "dropouts": {"count": day.lost_span_count, "first": [_span(span) for span in day.lost_spans]},
        "silences": {"count": day.silent_span_count, "first": [_span(span) for span in day.silent_spans]},
        "link_changes": {"count": day.change_count, "first": [_change(change) for change in day.changes]},
        "login_error": errors.get(HourState.NO_LOGIN),
        "check_error": errors.get(HourState.CHECK_FAILED),
    }


def _link(link: Link) -> dict[str, Any]:
    """One radio, or with ``others`` true the rest a speaker used past the most it is told apart by.

    Examples:
        >>> _link(OTHER_LINKS)
        {'bssid': None, 'freq_mhz': None, 'channel': None, 'others': True}
    """
    if link == OTHER_LINKS:
        return {"bssid": None, "freq_mhz": None, "channel": None, "others": True}
    return {"bssid": link.bssid, "freq_mhz": link.freq_mhz, "channel": link.channel, "others": False}


def _cell(cell: HourCell) -> dict[str, Any]:
    return {
        "hour": cell.hour,
        "state": _STATES[cell.state],
        "median_dbm": cell.median_dbm,
        "link": None if cell.link is None else _link(cell.link),
    }


def _span(span: Span) -> dict[str, Any]:
    return {
        "at": span.ts,
        "minutes": span.minutes,
        "lost_samples": span.lost,
        "not_reachable_samples": span.silent,
    }


def _change(change: LinkChange) -> dict[str, Any]:
    return {"at": change.ts, "before": _link(change.before), "after": _link(change.after)}
