"""The Wi-Fi report as ``wifi report --json`` prints it: every speaker's days, hours and events."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from soundtouch_watchdog.domain.wifi_report import OTHER_LINKS

if TYPE_CHECKING:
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


def wifi_report_json(report: WifiReport) -> dict[str, Any]:
    """The report's data; a time of day is epoch seconds.

    What counts samples (``sample_interval_s`` apart) says so in its key; ``minutes`` is a time.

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
    return {"device_id": speaker.device_id, "name": speaker.name, "days": [_day(day) for day in speaker.days]}


def _day(day: DayRow) -> dict[str, Any]:
    return {
        "day": str(day.window.day),
        "samples": day.samples,
        "expected": day.expected,
        "lost_samples": day.lost,
        "not_reachable_samples": day.silent,
        "no_login_samples": day.no_login,
        "tx_failed": day.tx_failed,
        "counter_resets": day.resets,
        "median_dbm": day.median_dbm,
        "weakest_dbm": day.weakest_dbm,
        "links": [{**_link(share.link), "samples": share.samples} for share in day.links],
        "hours": [_cell(cell) for cell in day.cells],
        "dropouts": {"count": day.lost_span_count, "first": [_span(span) for span in day.lost_spans]},
        "silences": {"count": day.silent_span_count, "first": [_span(span) for span in day.silent_spans]},
        "link_changes": {"count": day.change_count, "first": [_change(change) for change in day.changes]},
        "login_error": day.login_error,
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
        "state": cell.state.value,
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
