"""The daily Wi-Fi report as plain text: one letter per hour, the day's events, and a table.

The text is the message every notifier can send; the HTML mail draws the same records. The day table
is here alone, for a person who wants the exact figures.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from .wifi_report import HourState, whole_minutes

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .wifi_report import DayRow, Span, SpeakerReport, WifiReport

__all__ = ["NOT_MEASURED_WHY", "wifi_report_lines"]

_LETTERS: Final[Mapping[HourState, str]] = {
    HourState.LOST: "D",
    HourState.SILENT: "N",
    HourState.OFF_WIFI: "W",
    HourState.CHANGED: "C",
    HourState.NO_LOGIN: "?",
    HourState.CHECK_FAILED: "F",
    HourState.OK: ".",
    HourState.NO_SAMPLES: "-",
}
_LEGEND = (
    "Legend: D dropout (Wi-Fi link gone)  N not reachable (port 8090 silent)",
    "        C link change (access point or channel)  ? no ssh login",
    "        . ok  - no samples",
)
#: Only in a report that has them, for both are rare: the letter's line, the table's line, the column.
_RARE: Final[Mapping[HourState, tuple[str, str, str]]] = {
    HourState.OFF_WIFI: (
        "        W not on Wi-Fi (it answered, and its radio is on no network)",
        "        offwifi = answered while on no Wi-Fi",
        "offwifi",
    ),
    HourState.CHECK_FAILED: (
        "        F check failed (it brought no usable answer, for another reason than a login)",
        "        nocheck = the check itself failed",
        "nocheck",
    ),
}
_CLOCK_CHANGED = "A day the clock changed has 23 or 25 letters, from its midnight on."
_USUAL_HOURS = 24
_HOURS_HEAD = "              0     6     12    18   23"
_TABLE_HEAD = (
    "day", "speaker", "samples", "median", "weakest", "lost", "slow", "nologin", "tx_failed+", "resets", "links",
)  # fmt: skip
#: Why a speaker is no longer measured, as every form of the report says it.
NOT_MEASURED_WHY = "no longer among the Wi-Fi speakers the watchdog measures"
_EVENTS_TOLD = 8
_LINKS_TOLD = 4


def wifi_report_lines(report: WifiReport) -> list[str]:
    """The report's lines, as the plain text of a message holds them.

    Args:
        report: The report.

    Returns:
        The lines; blank ones separate its parts.
    """
    first, last = report.windows[0].day, report.windows[-1].day
    lines = [f"Wi-Fi per speaker and day on {report.site}, {first} to {last}.", "", *_LEGEND]
    lines += [*(letter for state, (letter, _, _) in _RARE.items() if report.has(state)), *_figures_legend(report)]
    if any(_clock_changed(day) for speaker in report.speakers[:1] for day in speaker.days):
        lines.append(_CLOCK_CHANGED)
    if not report.speakers:
        return [*lines, "", "No sample was recorded in these days: is Wi-Fi sampling running?"]
    lines += _access_points(report)
    for speaker in report.speakers:
        lines += ["", *_speaker_lines(speaker, report)]
    return [*lines, "", *_table(report)]


def _figures_legend(report: WifiReport) -> list[str]:
    intervals = " or ".join(str(seconds) for seconds in report.intervals_s)
    levels = ", ".join(f"{level} {words}" for level, words in report.limits.ranges())
    return [
        "Signal: median and weakest reading of a day in dBm, closer to 0 is stronger:",
        f"        {levels}",
        f"Table:  samples = checks made of those expected, one every {intervals} seconds",
        "        lost = checks without Wi-Fi, slow = on Wi-Fi but no answer, nologin = no ssh login",
        *(figure for state, (_, figure, _) in _RARE.items() if report.has(state)),
        "        tx_failed+ = failed sends the speaker counted, resets = times that count began anew",
        "        links = last byte of the access point's address @ MHz : checks on it",
    ]


def _hours_before(day: DayRow) -> int:
    # The clock hours a cut first day leaves out, so its letters stay under their hours.
    return day.cells[0].hour


def _clock_changed(day: DayRow) -> bool:
    return _hours_before(day) + day.window.hours != _USUAL_HOURS


def _access_points(report: WifiReport) -> list[str]:
    used = {link.bssid for speaker in report.speakers for day in speaker.days for link in (s.link for s in day.links)}
    named = [f"{bssid[-2:]} = {name}" for bssid, name in sorted(report.access_points.items()) if bssid in used]
    return ["", f"Access points: {', '.join(named)}"] if named else []


def _speaker_lines(speaker: SpeakerReport, report: WifiReport) -> list[str]:
    newest_first = speaker.days[::-1]
    lost, silent = (max(len(str(n)) for n in counts) for counts in _counts(newest_first))
    left = speaker.left
    note = [f"  not measured since {left.day}: {NOT_MEASURED_WHY}"] if left is not None else []
    lines = [speaker.name, *note, _HOURS_HEAD]
    for day in newest_first:
        letters = "".join(_LETTERS[cell.state] for cell in day.cells)
        letters = f"{' ' * _hours_before(day)}{letters}".ljust(_USUAL_HOURS)
        # The counts before it are of checks, as the legend says; the remarks are in minutes.
        remarks = f" (in checks)  {', '.join(day.remarks())}" if day.remarks() else ""
        lines.append(
            f"  {day.window.day}  {letters}  lost {day.lost:<{lost}}  slow {day.silent:<{silent}}  {_links(day)}"
            f"{remarks}"
        )
    for day in newest_first:
        lines += _event_lines(day)
    return lines


def _counts(days: Sequence[DayRow]) -> tuple[list[int], list[int]]:
    return [day.lost for day in days], [day.silent for day in days]


def _links(day: DayRow) -> str:
    if not day.links:
        return "links none"
    told = [f"{share.link.key}:{share.samples}" for share in day.links[:_LINKS_TOLD]]
    more = len(day.links) - len(told)
    return " ".join(["links", *told, *([f"+{more} more"] if more else [])])


def _event_lines(day: DayRow) -> list[str]:
    events = [(span.ts, _dropout(span)) for span in day.lost_spans]
    events += [(span.ts, _silence(span)) for span in day.silent_spans]
    events += [(c.ts, f"{c.at} link {c.before.key} -> {c.after.key}") for c in day.changes]
    if day.off_wifi:
        minutes = whole_minutes(day.time.off_wifi)
        events.append((day.off_wifi_ts, f"{day.off_wifi_at} answered while on no Wi-Fi, {minutes} minutes in all"))
    for failed in day.failures:
        what = "no ssh login" if failed.state is HourState.NO_LOGIN else "the check failed"
        events.append((failed.ts, f"{failed.at} {what}: {failed.error}"))
    if not events:
        return []
    total = day.lost_span_count + day.silent_span_count + day.change_count
    total += (day.off_wifi > 0) + len(day.failures)
    # Each list holds the day's first few, so the first few of all are among them.
    told = [f"    {words}" for _, words in sorted(events)[:_EVENTS_TOLD]]
    more = total - len(told)
    return [f"  events {day.window.day}:", *told, *([f"    +{more} more events"] if more else [])]


def _when(span: Span) -> str:
    return span.start if span.start == span.end else f"{span.start}-{span.end}"


def _dropout(span: Span) -> str:
    return f"{_when(span)} dropout, {whole_minutes(span.time.lost)} of {span.minutes} minutes lost"


def _silence(span: Span) -> str:
    return f"{_when(span)} not reachable, {whole_minutes(span.time.silent)} of {span.minutes} minutes without an answer"


def _table(report: WifiReport) -> list[str]:
    rows = [_TABLE_HEAD]
    for speaker in report.speakers:
        rows += [_table_row(speaker.name, day) for day in speaker.days[::-1]]
    days = [day for speaker in report.speakers for day in speaker.days[::-1]]
    if report.has(HourState.CHECK_FAILED):
        rows = _with_column(rows, HourState.CHECK_FAILED, [day.check_failed for day in days], after="nologin")
    if report.has(HourState.OFF_WIFI):
        rows = _with_column(rows, HourState.OFF_WIFI, [day.off_wifi for day in days], after="slow")
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    return ["  ".join(text.ljust(width) for text, width in zip(row, widths, strict=True)).rstrip() for row in rows]


def _with_column(
    rows: Sequence[tuple[str, ...]], state: HourState, figures: Sequence[int], *, after: str
) -> list[tuple[str, ...]]:
    place = rows[0].index(after) + 1
    column = [_RARE[state][2], *map(str, figures)]
    return [(*row[:place], figure, *row[place:]) for row, figure in zip(rows, column, strict=True)]


def _dbm(reading: int | None) -> str:
    return "-" if reading is None else str(reading)


def _table_row(name: str, day: DayRow) -> tuple[str, ...]:
    figures = (day.lost, day.silent, day.no_login, day.tx_failed, day.resets)
    return (
        str(day.window.day),
        name,
        f"{day.samples}/{day.expected}",
        _dbm(day.median_dbm),
        _dbm(day.weakest_dbm),
        *(str(figure) for figure in figures),
        _links(day).removeprefix("links "),
    )
