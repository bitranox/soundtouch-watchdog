"""The daily Wi-Fi report as cards of an HTML mail: a summary, a legend, and a card per speaker.

What a card shows is drawn by :mod:`.html_wifi_charts`; here are its words, and how much of it fits.
Gmail cuts a page off at about 100 KB of HTML and hides the rest behind a link, the footer with it:
Google names no figure, tests found the cut at 99.5 to 100.2 KB
(https://github.com/hteumeuleu/email-bugs/issues/41) and a mail test service advises staying under
80 KB. So a report too big for its room says less, step by step: fewer events a day and coarser
lanes first, then no charts for the healthiest speakers, with a line that says so. The plain text
beside it always holds every figure.
"""

from __future__ import annotations

from collections import Counter
from html import escape
from typing import TYPE_CHECKING, Final

from soundtouch_watchdog.domain.text import plural
from soundtouch_watchdog.domain.wifi_report import OTHER_LINKS, HourState, SignalLevel, coarser_runs

from .html_wifi_charts import (
    CARD,
    CHANGE_CHIP,
    DAY_NAMES,
    FONT,
    INK,
    LEVELS,
    MARKS,
    MUTED,
    Paint,
    chip,
    day_chart,
    lane_table,
    link_paints,
    window_grid,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from soundtouch_watchdog.domain.wifi_report import (
        DayRow,
        Link,
        LinkChange,
        LinkRun,
        Span,
        SpeakerReport,
        WifiReport,
    )

__all__ = ["wifi_sections"]

#: What to leave out step by step: events told per day, and stretches in a speaker's lanes.
_DETAIL: Final = ((8, 48), (4, 32), (2, 21), (1, 14), (0, 14))
_LANES = 6
_MANY_CHANGES = 3
_RADIOS_NAMED = 3
_WHOLE = 100
_MONTHS: Final = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
_WEAK = Paint("#a84a00", "#ffffff")
_FINE = Paint("#087f08", "#ffffff")
_UNKNOWN = Paint(MUTED, "#ffffff")
_CARD_OPEN = (
    "<table role=presentation class=st-card width=100% cellpadding=0 cellspacing=0 "
    f'style="table-layout:fixed;background:{CARD};border-radius:6px;"><tr>'
    f'<td class="st-body st-ink" style="padding:14px;font-family:{FONT};font-size:15px;line-height:1.45;'
    f'color:{INK};word-break:break-word;overflow-wrap:anywhere;">'
)
_CARD_CLOSE = "</td></tr></table>"


def wifi_sections(report: WifiReport, *, room: int) -> list[str]:
    """The report's sections in page order, as much of them as ``room`` holds.

    Args:
        report: The report.
        room: The bytes of markup left for it. The summary and the legend are given whatever it is.

    Returns:
        Markup in ASCII, one item per section.
    """
    head = [_ascii(_summary_card(report)), _ascii(_legend(report))]
    return head + _fitting_cards(report, room=room - sum(map(len, head)))


def _fitting_cards(report: WifiReport, *, room: int) -> list[str]:
    cards: list[str] = []
    paints = link_paints(report)
    for events, stretches in _DETAIL:
        cards = [
            _ascii(_speaker_card(speaker, report, paints, events=events, stretches=stretches))
            for speaker in report.speakers
        ]
        if sum(map(len, cards)) <= room:
            return cards
    # The healthiest come last, so theirs are the first charts to go.
    for index in range(len(cards) - 1, -1, -1):
        cards[index] = _ascii(_short_card(report.speakers[index], report))
        if sum(map(len, cards)) <= room:
            return cards
    while cards and sum(map(len, cards)) + len(_left_out(1)) > room:
        cards.pop()
    return [*cards, _left_out(len(report.speakers) - len(cards))]


def _ascii(markup: str) -> str:
    # One byte per character, so its length is its size, and nothing outside ASCII for a mail app.
    return markup.encode("ascii", "xmlcharrefreplace").decode("ascii")


def _left_out(speakers: int) -> str:
    words = f"{plural(speakers, 'more speaker')} left out here, to keep this mail small enough for every mail app"
    return f"{_CARD_OPEN}{words}: the plain text of this mail has their figures.{_CARD_CLOSE}"


def _short_card(speaker: SpeakerReport, report: WifiReport) -> str:
    changes = plural(speaker.change_count, "change")
    words = f"{changes} of channel or access point. No charts here, to keep this mail small enough for every mail app"
    return (
        f"{_CARD_OPEN}{_title(speaker, report)}{_figures(speaker, report)}<br>"
        f"{_muted(f'{words}: its hours are in the plain text of this mail.')}{_CARD_CLOSE}"
    )


def _muted(markup: str) -> str:
    return f"<span class=st-muted style=color:{MUTED}>{markup}</span>"


def _swatch(day: DayRow, report: WifiReport) -> str:
    # As in an hour's cell, a sample without Wi-Fi counts before one that could not log in.
    without = HourState.LOST if day.lost else HourState.NO_LOGIN if day.samples else HourState.NO_SAMPLES
    unknown = MARKS[without]
    if day.median_dbm is None and unknown.paint is not None:
        return chip(unknown.glyph, unknown.paint)
    return chip("", LEVELS[_level(day, report)])


def _level(day: DayRow, report: WifiReport) -> SignalLevel:
    return SignalLevel.VERY_WEAK if day.median_dbm is None else report.limits.level(day.median_dbm)


def _signal_words(day: DayRow, report: WifiReport) -> str:
    if day.median_dbm is None:
        if day.lost and day.lost == day.samples:
            return "no Wi-Fi"
        return "signal unknown" if day.samples else "no samples"
    return f"{day.median_dbm} dBm, {_level(day, report)}"


def _summary_card(report: WifiReport) -> str:
    rows = "".join(_summary_row(speaker, report) for speaker in report.speakers)
    none = "" if rows else "<br>No sample was recorded in these days: is Wi-Fi sampling running?"
    return (
        f"{_CARD_OPEN}<strong class=st-title style=font-size:20px>Wi-Fi report, {escape(report.site)}</strong><br>"
        f"{_muted(_long_day(report.day))}{none}"
        f'<table role=presentation class=i width=100% cellpadding=3 cellspacing=0 style="font-family:{FONT};'
        f'font-size:15px;color:{INK};">{rows}</table>{_CARD_CLOSE}'
    )


def _summary_row(speaker: SpeakerReport, report: WifiReport) -> str:
    day = speaker.last_day
    lost = f", <strong>{report.minutes(day.lost)} min lost</strong>" if day.lost else ""
    if day.silent:
        lost += f", {_mark(HourState.SILENT)} <strong>{report.minutes(day.silent)} min no answer</strong>"
    return (
        f"<tr><td>{_swatch(day, report)}&nbsp; <strong>{escape(speaker.name)}</strong></td>"
        f"<td align=right>{_signal_words(day, report)}{lost}</td></tr>"
    )


def _legend(report: WifiReport) -> str:
    levels = [f"{chip('', LEVELS[level])} {level} {_muted(words)}" for level, words in report.limits.ranges()]
    marks = [
        f"{chip(mark.glyph, mark.paint or LEVELS[SignalLevel.FAIR])} {mark.words}"
        for mark in MARKS.values()
        if mark.glyph
    ]
    items = ["".join(f'<span style="display:inline-block;margin:0 12px 4px 0;">{i}</span>' for i in part)
             for part in (levels, marks)]  # fmt: skip
    return (
        f"{_CARD_OPEN}<strong>How to read the colours</strong> (signal in dBm, closer to 0 is stronger)<br>"
        f"{'<br>'.join(items)}{_CARD_CLOSE}"
    )


def _speaker_card(
    speaker: SpeakerReport, report: WifiReport, paints: Mapping[Link, Paint], *, events: int, stretches: int
) -> str:
    day = speaker.last_day
    days = plural(len(report.windows), "day")
    changes = plural(speaker.change_count, "change") if speaker.change_count else "no changes"
    runs = coarser_runs(speaker, limit=max(stretches, len(report.windows)))
    return (
        f"{_CARD_OPEN}{_title(speaker, report)}{_figures(speaker, report)}"
        f"{_heading(_long_day(day.window.day))}{day_chart(day, report, paints)}"
        f"{_heading(f'Last {days}, hour by hour')}{window_grid(speaker, report)}"
        f"{_heading(f'Channel and access point, last {days}: {changes}')}{_lanes(speaker, runs, report, paints)}"
        f"{_heading('What happened')}{_events(speaker, report, told=events)}{_CARD_CLOSE}"
    )


def _title(speaker: SpeakerReport, report: WifiReport) -> str:
    glyph, words, paint = _badge(speaker.last_day, report)
    lost = " x" if paint.fill == INK else ""
    return (
        "<table role=presentation class=i width=100% cellpadding=0 cellspacing=0 "
        f'style="font-family:{FONT};color:{INK};">'
        f'<tr><td style="font-size:19px;"><strong class=st-title>{escape(speaker.name)}</strong></td>'
        f'<td align=right valign=top width=120><span class="st-badge{lost}" style="display:inline-block;'
        f"background:{paint.fill};color:{paint.text};font-size:12px;font-weight:bold;padding:3px 8px;border-radius:4px;"
        f'white-space:nowrap;">{glyph}{words}</span></td></tr></table>'
    )


def _badge(day: DayRow, report: WifiReport) -> tuple[str, str, Paint]:
    if day.lost:
        return "&#215; ", "DROPOUTS", Paint(INK, "#ffffff")
    silence = MARKS[HourState.SILENT]
    if report.silent_for_long(day) and silence.paint is not None:
        return f"{silence.glyph} ", "NO ANSWER", silence.paint
    if day.median_dbm is None:
        return "", "NO LOGIN" if day.samples else "NO SAMPLES", _UNKNOWN
    if _level(day, report) in (SignalLevel.WEAK, SignalLevel.VERY_WEAK):
        return "", "WEAK SIGNAL", _WEAK
    return "&#10003; ", "OK", _FINE


def _figures(speaker: SpeakerReport, report: WifiReport) -> str:
    day = speaker.last_day
    usual = "" if day.median_dbm is None else f"<strong style=font-size:28px>{day.median_dbm} dBm</strong> "
    words = _signal_words(day, report).rpartition(", ")[2]
    weakest = "" if day.weakest_dbm is None else f"Weakest {day.weakest_dbm} dBm. "
    lost = f"No Wi-Fi: {_day_and_window(day.lost, speaker.lost, report)}"
    silent = f" No answer: {_day_and_window(day.silent, speaker.silent, report)}" if speaker.silent else ""
    return f"<div>{usual}{_swatch(day, report)} {words}</div>{_muted(f'{weakest}{lost}{silent}')}"


def _day_and_window(day: int, window: int, report: WifiReport) -> str:
    # The day by name: a report sent after midnight but before its time of day is not about yesterday.
    days = plural(len(report.windows), "day")
    return f"{report.minutes(day)} min on {_short_day(report.day)}, {report.minutes(window)} min in {days}."


def _heading(words: str) -> str:
    return f'<div style="margin:16px 0 4px;font-size:14px;font-weight:bold;">{words}</div>'


def _long_day(day: date) -> str:
    return f"{DAY_NAMES[day.weekday()]} {_short_day(day)}"


def _short_day(day: date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]}"


def _radio(link: Link, report: WifiReport) -> str:
    if link == OTHER_LINKS:
        return "other channels"
    return f"channel {link.channel} ({link.band}, {escape(report.access_point(link))})"


def _lanes(speaker: SpeakerReport, runs: Sequence[LinkRun], report: WifiReport, paints: Mapping[Link, Paint]) -> str:
    """A lane per radio, drawn from ``runs``; its words count the speaker's whole time on it.

    Args:
        speaker: The speaker.
        runs: Its runs, as coarse as there is room for.
        report: The report.
        paints: A colour per radio.
    """
    used = {run.link: run.seconds for run in speaker.radio_time if run.link is not None}
    if not used:
        return _muted("No access point is known for these days.")
    if len(used) == 1:
        [link] = used
        words = _radio(link, report)
        known = f": {_share(used[link], report)} of {_whole_window(report)}" if _unknown_time(speaker, report) else ""
        return f"{chip('', paints[link])} {words[0].upper()}{words[1:]}, all the time it is known{known}"
    shown = sorted(used, key=lambda link: used[link], reverse=True)[:_LANES]
    drawn: Counter[Link | None] = Counter()
    for run in runs:
        drawn[run.link] += run.seconds
    words = {link: f"{_share(used[link], report)} of {_whole_window(report)}" for link in used if link in shown}
    lanes = "".join(
        _lane_words(link, share, report) + lane_table(link, runs, paints[link])
        for link, share in words.items()
        if drawn[link]
    )
    undrawn = "".join(
        _lane_words(link, f"{share}{_too_short(link, speaker)}", report)
        for link, share in words.items()
        if not drawn[link]
    )
    notes: list[str] = []
    if any(drawn[link] != seconds for link, seconds in used.items()):
        notes.append("The lanes are drawn coarser than the changes came; the shares count every minute.")
    if rest := [f"{_radio(link, report)} {_share(used[link], report)}" for link in used if link not in shown]:
        notes.append(f"Also used: {', '.join(rest)}.")
    if unknown := _unknown_time(speaker, report):
        # Without this, a reader misses what the shares do not add up to.
        why = "no Wi-Fi, no ssh login or no samples"
        notes.append(f"No channel is known for the other {_share(unknown, report)}: {why}.")
    axis = _day_axis(report) if lanes else ""
    return f"{lanes}{axis}{undrawn}{_muted(' '.join(notes)) if notes else ''}"


def _unknown_time(speaker: SpeakerReport, report: WifiReport) -> int:
    """The time no channel is known for, in seconds; 0 when it is too short for the shares to miss it."""
    total = _seconds(report)
    unknown = total - sum(run.seconds for run in speaker.radio_time)
    return unknown if round(_WHOLE * unknown / total) else 0


def _seconds(report: WifiReport) -> int:
    return report.windows[-1].end - report.windows[0].start


def _whole_window(report: WifiReport) -> str:
    return "the day" if len(report.windows) == 1 else f"the {len(report.windows)} days"


def _share(seconds: int, report: WifiReport) -> str:
    total = _seconds(report)
    percent = round(_WHOLE * seconds / total)
    if percent == _WHOLE and seconds < total:
        return "over 99%"
    return f"{percent or 'under 1'}%"


def _too_short(link: Link, speaker: SpeakerReport) -> str:
    # A radio that never led for a whole step of the lanes has no colour in them: its days say where.
    days = sum(any(share.link == link for share in day.links) for day in speaker.days)
    return f", on {days} of {plural(len(speaker.days), 'day')}, each time too short to draw"


def _lane_words(link: Link, share: str, report: WifiReport) -> str:
    name = "Other channels" if link == OTHER_LINKS else f"Channel {link.channel}"
    where = "" if link == OTHER_LINKS else f"{link.band}, access point {escape(report.access_point(link))}, "
    return f'<div style="font-size:13px;margin:6px 0 2px;"><strong>{name}</strong> {_muted(f"{where}{share}")}</div>'


def _day_axis(report: WifiReport) -> str:
    # Past a week the names would run into each other: the day of the month alone says enough.
    short = len(report.windows) > len(DAY_NAMES)
    names = [f"{'' if short else DAY_NAMES[w.day.weekday()][:3] + ' '}{w.day.day}" for w in report.windows]
    return (
        f'<table role=presentation class=st-muted width=100% cellpadding=0 cellspacing=0 style="'
        f'table-layout:fixed;font-family:{FONT};font-size:11px;color:{MUTED};"><tr><td>{"<td>".join(names)}</table>'
    )


def _events(speaker: SpeakerReport, report: WifiReport, *, told: int) -> str:
    days: list[str] = []
    fix_told = ""
    for day in speaker.days[::-1]:
        lines = _day_lines(day, report, same_fix=day.login_error == fix_told)
        fix_told = day.login_error or fix_told
        if lines:
            days.append(_day_events(day, lines, told=told))
    if not days:
        return _muted(f"No errors and no change of access point in {plural(len(report.windows), 'day')}.")
    return "".join(days)


def _day_events(day: DayRow, lines: Sequence[str], *, told: int) -> str:
    changes = day.change_count if day.change_count < _MANY_CHANGES else 1
    more = day.spell_count + changes + (day.login_error is not None) - min(told, len(lines))
    counted = f"<br>{_muted(f'+{more} more')}" if more and told else f": {plural(more, 'event')}" if more else ""
    return (
        f'<div style="margin:6px 0 0;font-size:14px;"><strong>{_long_day(day.window.day)}</strong>'
        f"{''.join(f'<br>{line}' for line in lines[:told])}{counted}</div>"
    )


def _day_lines(day: DayRow, report: WifiReport, *, same_fix: bool) -> list[str]:
    lines = [(spell.ts, _spell(spell, report)) for spell in day.spells]
    if day.change_count >= _MANY_CHANGES:
        lines.append((day.changes[0].ts, _many_changes(day, report)))
    else:
        lines += [(change.ts, _change(change, report)) for change in day.changes]
    if day.login_error is not None:
        why = "as above" if same_fix else escape(day.login_error)
        lines.append((day.login_error_ts, f"{_mark(HourState.NO_LOGIN)} {day.login_error_at}: no ssh login, {why}"))
    return [words for _, words in sorted(lines)]


def _mark(state: HourState) -> str:
    return chip(MARKS[state].glyph, MARKS[state].paint or CHANGE_CHIP)


def _spell(spell: Span, report: WifiReport) -> str:
    until = "" if spell.start == spell.end else f" to {spell.end}"
    what = [f"no Wi-Fi for {report.minutes(spell.lost)} min"] if spell.lost else []
    what += [f"on Wi-Fi but no answer for {report.minutes(spell.silent)} min"] if spell.silent else []
    return f"{_mark(HourState.LOST if spell.lost else HourState.SILENT)} {spell.start}{until}: {', '.join(what)}"


def _change(change: LinkChange, report: WifiReport) -> str:
    before, after = change.before, change.after
    if before.freq_mhz == after.freq_mhz:
        names = f"{escape(report.access_point(before))} to {escape(report.access_point(after))}"
        words = f"changed access point, {names}; still channel {after.channel}"
    else:
        words = f"changed from {_radio(before, report)} to {_radio(after, report)}"
    return f"{_mark(HourState.CHANGED)} {change.at}: {words}"


def _many_changes(day: DayRow, report: WifiReport) -> str:
    named = [_radio(share.link, report) for share in day.links[:_RADIOS_NAMED]]
    more = len(day.links) - len(named)
    among = " and ".join([*named, *([f"{more} more"] if more else [])])
    when = f"{day.changes[0].at} to {day.last_change_at}"
    return f"{_mark(HourState.CHANGED)} {when}: {day.change_count} changes, between {among}"
