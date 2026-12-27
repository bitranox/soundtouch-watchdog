"""The daily Wi-Fi report as plain text: one letter per hour, the day's events, and a table.

The text is the message every notifier can send; the HTML mail draws the same records. The day table
is here alone, for a person who wants the exact figures.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .wifi_report import OTHER_LINKS, HourState, whole_minutes

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from .spoken import Words
    from .wifi_report import DayRow, Link, Span, SpeakerReport, WifiReport

__all__ = ["NOT_MEASURED_WHY", "NO_SAMPLE_AT_ALL", "wifi_report_lines"]

_LETTERS: Final[Mapping[HourState, str]] = MappingProxyType(
    {
        HourState.LOST: "D",
        HourState.SILENT: "N",
        HourState.OFF_WIFI: "W",
        HourState.CHANGED: "C",
        HourState.NO_LOGIN: "?",
        HourState.CHECK_FAILED: "F",
        HourState.OK: ".",
        HourState.NO_SAMPLES: "-",
    }
)
_LEGEND = (
    "Legend: D dropout (Wi-Fi link gone)  N not reachable (port 8090 silent)",
    "        C link change (access point or channel)  ? no ssh login",
    "        . ok  - no samples",
)
#: Only in a report that has them, for both are rare: the letter's line, the table's line, the column.
_RARE: Final[Mapping[HourState, tuple[str, str, str]]] = MappingProxyType(
    {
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
)
_LOST_LEGEND = ("        lost = checks without Wi-Fi, slow = on Wi-Fi but no answer, nologin = no ssh login",)
_SENDS_LEGEND = (
    "        tx_failed+ = failed sends the speaker counted, resets = times that count began anew",
    "        links = last byte of the access point's address @ MHz : checks on it",
)
_CLOCK_CHANGED = "A day the clock changed has 23 or 25 letters, from its midnight on."
_USUAL_HOURS = 24
_HOURS_HEAD = "              0     6     12    18   23"
_TABLE_HEAD = (
    "day", "speaker", "samples", "median", "weakest", "lost", "slow", "nologin", "tx_failed+", "resets", "links",
)  # fmt: skip
#: Why a speaker is no longer measured, as every form of the report says it.
NOT_MEASURED_WHY = "no longer among the Wi-Fi speakers the watchdog measures"
#: Instead of every figure of a report that has none.
NO_SAMPLE_AT_ALL = "No sample was recorded in these days: is Wi-Fi sampling running?"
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
    say = report.words.say
    head = say("Wi-Fi per speaker and day on {site}, {first} to {last}.", site=report.site, first=first, last=last)
    lines = [head, "", *(_indented(line, say) for line in _LEGEND)]
    lines += [
        *(_indented(letter, say) for state, (letter, _, _) in _RARE.items() if report.has(state)),
        *_figures_legend(report),
    ]
    if any(_clock_changed(day) for speaker in report.speakers[:1] for day in speaker.days):
        lines.append(say(_CLOCK_CHANGED))
    if not report.speakers:
        return [*lines, "", say(NO_SAMPLE_AT_ALL)]
    lines += _access_points(report)
    for speaker in report.speakers:
        lines += ["", *_speaker_lines(speaker, report)]
    return [*lines, "", *_table(report)]


def _indented(line: str, say: Callable[[str], str]) -> str:
    # The indent sets a line under the one it goes on from: it is layout, not text.
    text = line.lstrip(" ")
    return line[: len(line) - len(text)] + say(text)


def _figures_legend(report: WifiReport) -> list[str]:
    say = report.words.say
    intervals = say(" or ").join(str(seconds) for seconds in report.intervals_s)
    levels = ", ".join(f"{say(level.value)} {report.words.own_text(dbm)}" for level, dbm in report.limits.ranges())
    return [
        say("Signal: median and weakest reading of a day in dBm, closer to 0 is stronger:"),
        f"        {levels}",
        say("Table:  samples = checks made of those expected, one every {intervals} seconds", intervals=intervals),
        *(_indented(line, say) for line in _LOST_LEGEND),
        *(_indented(figure, say) for state, (_, figure, _) in _RARE.items() if report.has(state)),
        *(_indented(line, say) for line in _SENDS_LEGEND),
    ]


def _hours_before(day: DayRow) -> int:
    # The clock hours a cut first day leaves out, so its letters stay under their hours.
    return day.cells[0].hour


def _clock_changed(day: DayRow) -> bool:
    return _hours_before(day) + day.window.hours != _USUAL_HOURS


def _access_points(report: WifiReport) -> list[str]:
    used = {link.bssid for speaker in report.speakers for day in speaker.days for link in (s.link for s in day.links)}
    named = [f"{bssid[-2:]} = {name}" for bssid, name in sorted(report.access_points.items()) if bssid in used]
    return ["", report.words.say("Access points: {names}", names=", ".join(named))] if named else []


def _speaker_lines(speaker: SpeakerReport, report: WifiReport) -> list[str]:
    newest_first = speaker.days[::-1]
    lost, silent = (max(len(str(n)) for n in counts) for counts in _counts(newest_first))
    left = speaker.left
    say = report.words.say
    why = say(NOT_MEASURED_WHY)
    note = [f"  {say('not measured since {day}: {why}', day=left.day, why=why)}"] if left is not None else []
    lines = [speaker.name, *note, _HOURS_HEAD]
    for day in newest_first:
        letters = "".join(_LETTERS[cell.state] for cell in day.cells)
        letters = f"{' ' * _hours_before(day)}{letters}".ljust(_USUAL_HOURS)
        # The counts before it are of checks, as the legend says; the remarks are in minutes.
        told = ", ".join(report.words.own_text(remark) for remark in day.remarks())
        remarks = f" {say('(in checks)')}  {told}" if told else ""
        lines.append(
            f"  {day.window.day}  {letters}  {say('lost')} {day.lost:<{lost}}  {say('slow')} {day.silent:<{silent}}"
            f"  {say('links')} {_links(day, say)}{remarks}"
        )
    for day in newest_first:
        lines += _event_lines(day, report.words)
    return lines


def _counts(days: Sequence[DayRow]) -> tuple[list[int], list[int]]:
    return [day.lost for day in days], [day.silent for day in days]


def _link(link: Link, say: Callable[..., str]) -> str:
    return say("others") if link == OTHER_LINKS else link.key


def _links(day: DayRow, say: Callable[..., str]) -> str:
    if not day.links:
        return say("none")
    told = [f"{_link(share.link, say)}:{share.samples}" for share in day.links[:_LINKS_TOLD]]
    more = len(day.links) - len(told)
    return " ".join([*told, *([say("+{more} more", more=more)] if more else [])])


def _event_lines(day: DayRow, words: Words) -> list[str]:
    say = words.say
    events = [(span.ts, _dropout(span, say)) for span in day.lost_spans]
    events += [(span.ts, _silence(span, say)) for span in day.silent_spans]
    links = [
        (c, say("link {before} -> {after}", before=_link(c.before, say), after=_link(c.after, say)))
        for c in day.changes
    ]
    events += [(change.ts, f"{change.at} {told}") for change, told in links]
    if day.off_wifi:
        minutes = whole_minutes(day.time.off_wifi)
        off = say("answered while on no Wi-Fi, {minutes} minutes in all", minutes=minutes)
        events.append((day.off_wifi_ts, f"{day.off_wifi_at} {off}"))
    for failed in day.failures:
        events.append((failed.ts, f"{failed.at} {say(failed.what)}: {words.sentence(failed.error)}"))
    if not events:
        return []
    total = day.lost_span_count + day.silent_span_count + day.change_count
    total += (day.off_wifi > 0) + len(day.failures)
    # Each list holds the day's first few, so the first few of all are among them.
    told = [f"    {event}" for _, event in sorted(events)[:_EVENTS_TOLD]]
    more = total - len(told)
    rest = [f"    {say('+{more} more events', more=more)}"] if more else []
    return [f"  {say('events')} {day.window.day}:", *told, *rest]


def _when(span: Span) -> str:
    return span.start if span.start == span.end else f"{span.start}-{span.end}"


def _dropout(span: Span, say: Callable[..., str]) -> str:
    lost = whole_minutes(span.time.lost)
    told = say("dropout, {lost} of {minutes} minutes lost", lost=lost, minutes=span.minutes)
    return f"{_when(span)} {told}"


def _silence(span: Span, say: Callable[..., str]) -> str:
    silent = whole_minutes(span.time.silent)
    template = "not reachable, {silent} of {minutes} minutes without an answer"
    return f"{_when(span)} {say(template, silent=silent, minutes=span.minutes)}"


def _table(report: WifiReport) -> list[str]:
    rows: list[tuple[str, ...]] = [_TABLE_HEAD]
    for speaker in report.speakers:
        rows += [_table_row(speaker.name, day, report.words.say) for day in speaker.days[::-1]]
    days = [day for speaker in report.speakers for day in speaker.days[::-1]]
    if report.has(HourState.CHECK_FAILED):
        rows = _with_column(rows, HourState.CHECK_FAILED, [day.check_failed for day in days], after="nologin")
    if report.has(HourState.OFF_WIFI):
        rows = _with_column(rows, HourState.OFF_WIFI, [day.off_wifi for day in days], after="slow")
    rows[0] = tuple(report.words.say(column) for column in rows[0])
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


def _table_row(name: str, day: DayRow, say: Callable[..., str]) -> tuple[str, ...]:
    figures = (day.lost, day.silent, day.no_login, day.tx_failed, day.resets)
    return (
        str(day.window.day),
        name,
        f"{day.samples}/{day.expected}",
        _dbm(day.median_dbm),
        _dbm(day.weakest_dbm),
        *(str(figure) for figure in figures),
        _links(day, say),
    )
