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
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from soundtouch_watchdog.domain.text import plural
from soundtouch_watchdog.domain.wifi_report import OTHER_LINKS, HourState, SignalLevel, coarser_runs, whole_minutes
from soundtouch_watchdog.domain.wifi_report_text import NOT_MEASURED_WHY

from .html_wifi_charts import (
    CARD,
    CHANGE_CHIP,
    DAY_NAMES,
    FONT,
    INK,
    LEVELS,
    MARKS,
    MUTED,
    NO_READING,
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
        Failure,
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
# Earlier days named with their unknown time; the plain text has the rest.
_BLIND_TOLD = 3
_RADIOS_NAMED = 3
_WHOLE = 100
_MONTHS: Final = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
_WEAK = Paint("#a84a00", "#ffffff")
_FINE = Paint("#087f08", "#ffffff")
_UNKNOWN = Paint(MUTED, "#ffffff")
_UNKNOWN_BADGES: Final[Mapping[HourState, str]] = MappingProxyType(
    {
        HourState.NO_LOGIN: "NO LOGIN",
        HourState.CHECK_FAILED: "CHECK FAILED",
        HourState.NO_SAMPLES: "NO SAMPLES",
    }
)
_MARKED_BADGES: Final[Mapping[HourState, str]] = MappingProxyType(
    {HourState.SILENT: "NO ANSWER", HourState.OFF_WIFI: "NOT ON WI-FI"}
)
#: What a day without a signal reading is told as; any other such day has an unknown signal.
_WITHOUT_SIGNAL: Final[Mapping[HourState, str]] = MappingProxyType(
    {HourState.LOST: "no Wi-Fi", HourState.OFF_WIFI: "not on Wi-Fi"}
)
#: Why no channel is known for a time.
_WITHOUT_CHANNEL: Final[Mapping[HourState, str]] = MappingProxyType(
    {
        HourState.LOST: "no Wi-Fi",
        HourState.OFF_WIFI: "not on Wi-Fi",
        HourState.NO_LOGIN: "no ssh login",
        HourState.CHECK_FAILED: "failed checks",
        HourState.OK: "answers that named no channel",
        HourState.NO_SAMPLES: "no samples",
    }
)
#: Marks the legend explains only in a report that has them, for they are rare.
_RARE: Final = (HourState.OFF_WIFI, HourState.CHECK_FAILED)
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
    # Those no longer measured come last and the healthiest before them: theirs are the first charts to go.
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
    if day.mostly_unknown:
        return _mark(day.most_unknown_by)
    if day.median_dbm is not None:
        return chip("", LEVELS[report.limits.level(day.median_dbm)])
    state = _without_signal(day)
    return _mark(state) if state in _WITHOUT_SIGNAL else chip("", NO_READING)


def _signal_words(day: DayRow, report: WifiReport) -> str:
    if not day.samples:
        return "no samples"
    if day.mostly_unknown:
        return "mostly unknown"
    if day.median_dbm is not None:
        return f"{day.median_dbm} dBm, {report.limits.level(day.median_dbm)}"
    return _WITHOUT_SIGNAL.get(_without_signal(day), "signal unknown")


def _without_signal(day: DayRow) -> HourState:
    """What a day without a signal reading had in its place, for the words beside its badge.

    The badge's own trouble when that is being on no network; else what took most of the known time,
    ``OK`` standing for the answers that named no signal.
    """
    if day.trouble is HourState.OFF_WIFI:
        return HourState.OFF_WIFI
    spent = {HourState.LOST: day.time.lost, HourState.OFF_WIFI: day.time.off_wifi}
    spent[HourState.OK] = day.window.seconds - day.time.unknown - sum(spent.values())
    return max(spent, key=spent.__getitem__)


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
    if speaker.left is not None:
        return (
            f"<tr><td>{_mark(HourState.NO_SAMPLES)}&nbsp; <strong>{escape(speaker.name)}</strong></td>"
            f"<td align=right>not measured since {_short_day(speaker.left.day)}</td></tr>"
        )
    told = [("", day.time.lost, "lost"), (_mark(HourState.SILENT) + " ", day.time.silent, "no answer")]
    told.append((_mark(HourState.OFF_WIFI) + " ", day.time.off_wifi, "not on Wi-Fi"))
    if day.samples and day.unknown_for_long:
        told += [("", day.time.no_login, "no login"), ("", day.time.check_failed, "check failed")]
        told.append(("", day.time.missing, "no samples"))
    figures = "".join(
        f", {mark}<strong>{whole_minutes(seconds)} min {what}</strong>" for mark, seconds, what in told if seconds
    )
    return (
        f"<tr><td>{_swatch(day, report)}&nbsp; <strong>{escape(speaker.name)}</strong></td>"
        f"<td align=right>{_signal_words(day, report)}{figures}</td></tr>"
    )


def _legend(report: WifiReport) -> str:
    levels = [f"{chip('', LEVELS[level])} {level} {_muted(words)}" for level, words in report.limits.ranges()]
    marks = [
        f"{chip(mark.glyph, mark.paint or LEVELS[SignalLevel.FAIR])} {mark.words}"
        for state, mark in MARKS.items()
        if mark.glyph and (state not in _RARE or report.has(state))
    ]
    if _any_signal_unsaid(report):
        marks.append(f"{chip('', NO_READING)} answered, signal unknown")
    items = ["".join(f'<span style="display:inline-block;margin:0 12px 4px 0;">{i}</span>' for i in part)
             for part in (levels, marks)]  # fmt: skip
    return (
        f"{_CARD_OPEN}<strong>How to read the colours</strong> (signal in dBm, closer to 0 is stronger)<br>"
        f"{'<br>'.join(items)}{_CARD_CLOSE}"
    )


def _any_signal_unsaid(report: WifiReport) -> bool:
    """Whether an hour is drawn in the colour of a login that worked and named no signal."""
    cells = (cell for speaker in report.speakers for day in speaker.days for cell in day.cells)
    return any(cell.median_dbm is None and MARKS[cell.state].paint is None for cell in cells)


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
    if speaker.left is None:
        glyph, words, paint = _badge(speaker.last_day, report)
    else:
        glyph, words, paint = "", "NOT MEASURED", _UNKNOWN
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
    state = day.trouble
    if state is None:
        return _signal_badge(day, report)
    if state is HourState.LOST:
        return "&#215; ", "DROPOUTS", Paint(INK, "#ffffff")
    if state in _UNKNOWN_BADGES:
        return "", _UNKNOWN_BADGES[state], _UNKNOWN
    mark = MARKS[state]
    return f"{mark.glyph} ", _MARKED_BADGES[state], mark.paint or _UNKNOWN


def _signal_badge(day: DayRow, report: WifiReport) -> tuple[str, str, Paint]:
    if day.median_dbm is None:
        return "", "SIGNAL UNKNOWN", _UNKNOWN
    # The rule that decides whether the report is sent decides the OK too: its reader compares the two.
    if day.fine(report.limits):
        return "&#10003; ", "OK", _FINE
    return "", "WEAK SIGNAL", _WEAK


def _figures(speaker: SpeakerReport, report: WifiReport) -> str:
    if speaker.left is None:
        return _day_figures(speaker, report)
    note = f"Not measured since {_short_day(speaker.left.day)}: {NOT_MEASURED_WHY}."
    return f"<div><strong>{note}</strong></div>{_day_figures(speaker, report)}"


def _day_figures(speaker: SpeakerReport, report: WifiReport) -> str:
    day = speaker.last_day
    usual = weakest = ""
    if day.median_dbm is not None and day.mostly_unknown:
        weakest = f"Where it is known, {day.median_dbm} dBm, at the weakest {day.weakest_dbm} dBm. "
    elif day.median_dbm is not None:
        usual = f"<strong style=font-size:28px>{day.median_dbm} dBm</strong> "
        weakest = f"Weakest {day.weakest_dbm} dBm. "
    words = _signal_words(day, report).rpartition(", ")[2]
    spent = speaker.time
    told = [("No Wi-Fi", day.time.lost, spent.lost, True), ("No answer", day.time.silent, spent.silent, False)]
    told.append(("Not on Wi-Fi", day.time.off_wifi, spent.off_wifi, False))
    if day.unknown_for_long:
        unknown = [
            ("No login", day.time.no_login, spent.no_login),
            ("Check failed", day.time.check_failed, spent.check_failed),
        ]
        unknown.append(("No samples", day.time.missing, spent.missing))
        # Only what the day had: they are about its badge, not about another day's.
        told += [(what, on_day, whole, False) for what, on_day, whole in unknown if on_day]
    figures = " ".join(
        f"{what}: {_day_and_window(on_day, whole, report)}" for what, on_day, whole, always in told if whole or always
    )
    return f"<div>{usual}{_swatch(day, report)} {words}</div>{_muted(f'{weakest}{figures}')}"


def _day_and_window(day_s: int, window_s: int, report: WifiReport) -> str:
    # The day by name: a report sent after midnight but before its time of day is not about yesterday.
    days = plural(len(report.windows), "day")
    return f"{whole_minutes(day_s)} min on {_short_day(report.day)}, {whole_minutes(window_s)} min in {days}."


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
        *most, last = [_WITHOUT_CHANNEL[state] for state in speaker.radio_unknown]
        why = f"{', '.join(most)} or {last}" if most else last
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
    above: dict[HourState, str] = {}
    for day in speaker.days[::-1]:
        lines = _day_lines(day, report, above=above)
        # A line cut off here is not above anything.
        shown = [failed for failed in day.failures if _failure_line(failed, above=above) in lines[:told]]
        above |= {failed.state: failed.error for failed in shown}
        if lines:
            days.append(_day_events(day, lines, told=told))
    blind = _blind_before(speaker)
    if not days:
        return _muted(f"{_nothing_happened(speaker)}{blind}")
    return f"{''.join(days)}{_muted(blind)}" if blind else "".join(days)


def _nothing_happened(speaker: SpeakerReport) -> str:
    unknown = sum(day.mostly_unknown for day in speaker.days)
    known = len(speaker.days) - unknown
    if not known:
        return f"Too little is known of {plural(unknown, 'day')} to say whether anything happened."
    rest = f"; too little is known of the other {plural(unknown, 'day')} to say" if unknown else ""
    partly = any(day.too_unknown and not day.mostly_unknown for day in speaker.days)
    limit = ", as far as known" if partly else ""
    return f"No errors and no change of access point in {plural(known, 'day')}{limit}{rest}."


def _blind_before(speaker: SpeakerReport) -> str:
    """The earlier days known only in part, which can be why the report is sent; the last day's figures tell its own."""
    days = [day for day in speaker.days[-2::-1] if day.too_unknown and not day.mostly_unknown]
    if not days:
        return ""
    told = [f"{whole_minutes(day.time.unknown)} min on {_short_day(day.window.day)}" for day in days[:_BLIND_TOLD]]
    more = f" and on {plural(len(days) - _BLIND_TOLD, 'more day')}" if len(days) > _BLIND_TOLD else ""
    return f" Unknown: {', '.join(told)}{more}."


def _day_events(day: DayRow, lines: Sequence[str], *, told: int) -> str:
    changes = day.change_count if day.change_count < _MANY_CHANGES else 1
    count = day.spell_count + changes + (day.off_wifi > 0) + len(day.failures)
    more = count - min(told, len(lines))
    counted = f"<br>{_muted(f'+{more} more')}" if more and told else f": {plural(more, 'event')}" if more else ""
    return (
        f'<div style="margin:6px 0 0;font-size:14px;"><strong>{_long_day(day.window.day)}</strong>'
        f"{''.join(f'<br>{line}' for line in lines[:told])}{counted}</div>"
    )


def _day_lines(day: DayRow, report: WifiReport, *, above: Mapping[HourState, str]) -> list[str]:
    lines = [(spell.ts, _spell(spell)) for spell in day.spells]
    if day.change_count >= _MANY_CHANGES:
        lines.append((day.changes[0].ts, _many_changes(day, report)))
    else:
        lines += [(change.ts, _change(change, report)) for change in day.changes]
    if day.off_wifi:
        minutes = whole_minutes(day.time.off_wifi)
        words = f"{_mark(HourState.OFF_WIFI)} {day.off_wifi_at}: answered, but not on Wi-Fi, {minutes} min in all"
        lines.append((day.off_wifi_ts, words))
    lines += [(failed.ts, _failure_line(failed, above=above)) for failed in day.failures]
    return [words for _, words in sorted(lines)]


def _failure_line(failed: Failure, *, above: Mapping[HourState, str]) -> str:
    """A failed login or check with its error, or a pointer to the last one of its kind above."""
    why = "as above" if above.get(failed.state) == failed.error else escape(failed.error)
    what = "no ssh login" if failed.state is HourState.NO_LOGIN else "the check failed"
    return f"{_mark(failed.state)} {failed.at}: {what}, {why}"


def _mark(state: HourState) -> str:
    return chip(MARKS[state].glyph, MARKS[state].paint or CHANGE_CHIP)


def _spell(spell: Span) -> str:
    until = "" if spell.start == spell.end else f" to {spell.end}"
    what = [f"no Wi-Fi for {whole_minutes(spell.time.lost)} min"] if spell.lost else []
    what += [f"on Wi-Fi but no answer for {whole_minutes(spell.time.silent)} min"] if spell.silent else []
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
