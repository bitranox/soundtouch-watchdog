"""The daily Wi-Fi report's charts as tables: colours and marks, no image, no SVG, no script.

A mail holds up to eight speakers over fourteen days, and Gmail cuts off a page of about 100 KB
(:mod:`.html_wifi`), so the markup here is lean on purpose: attributes without quotes, the optional
end tags of rows and cells left out, and a row painted once in its commonest colour, so that only
the cells that differ name one. Every colour sits in an attribute or an inline style; the classes
only add the dark variant.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from html import escape
from itertools import groupby, pairwise
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from soundtouch_watchdog.domain.text import clip
from soundtouch_watchdog.domain.wifi_report import OTHER_LINKS, HourState, SignalLevel, by_clock_hour

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from soundtouch_watchdog.domain.spoken import Words
    from soundtouch_watchdog.domain.wifi_report import (
        DayRow,
        HourCell,
        Link,
        LinkRun,
        SpeakerReport,
        WifiReport,
    )

__all__ = [
    "CARD",
    "CHANGE_CHIP",
    "DAY_NAMES",
    "FONT",
    "INK",
    "LEVELS",
    "LINKS",
    "MARKS",
    "MUTED",
    "NO_READING",
    "WIFI_STYLE",
    "Mark",
    "Paint",
    "chip",
    "day_chart",
    "day_label",
    "lane_table",
    "link_paints",
    "window_grid",
]

FONT = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
INK = "#1f1e1c"
MUTED = "#6b6963"
CARD = "#fbfbfa"
_TRACK = "#efede8"
_WHITE = "#fff"
_BLACK = "#000"
#: In English, as every text is before its report's words say it: strftime would follow the host's locale.
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass(frozen=True, slots=True)
class Paint:
    """A fill and the colour text on it is written in, which has to reach 4.5:1.

    Attributes:
        fill: The background.
        text: The text on it.
    """

    fill: str
    text: str


@dataclass(frozen=True, slots=True)
class Mark:
    """What a cell shows for an hour that was not simply fine.

    Attributes:
        glyph: The mark, as a character reference or ASCII.
        paint: Its colours; ``None`` to sit on the colour of the hour's signal.
        words: What it means, as the legend says it.
    """

    glyph: str
    paint: Paint | None
    words: str


#: One colour per signal level; black reads better than white on the first three.
LEVELS: Final[Mapping[SignalLevel, Paint]] = MappingProxyType(
    {
        SignalLevel.GOOD: Paint("#1f8a3b", _BLACK),
        SignalLevel.FAIR: Paint("#f5c02c", _BLACK),
        SignalLevel.WEAK: Paint("#ee7420", _BLACK),
        SignalLevel.VERY_WEAK: Paint("#b3202a", _WHITE),
    }
)
MARKS: Final[Mapping[HourState, Mark]] = MappingProxyType(
    {
        HourState.LOST: Mark("&#215;", Paint(INK, _WHITE), "no Wi-Fi"),
        HourState.SILENT: Mark("!", Paint("#6a4ce2", _WHITE), "on Wi-Fi, no answer"),
        HourState.OFF_WIFI: Mark("&#9675;", Paint("#cfe8e4", _BLACK), "answered, not on Wi-Fi"),
        HourState.CHANGED: Mark("&#8644;", None, "changed channel or access point"),
        HourState.NO_LOGIN: Mark("?", Paint("#9c9890", _BLACK), "no ssh login, signal unknown"),
        HourState.CHECK_FAILED: Mark("&#9651;", Paint("#d3cadf", _BLACK), "the check failed, signal unknown"),
        HourState.OK: Mark("", None, "fine"),
        HourState.NO_SAMPLES: Mark("&#8211;", Paint("#e6e4df", _BLACK), "no samples"),
    }
)
#: An hour that was fine and still has no signal reading.
NO_READING = Paint("#e6e4df", _BLACK)
#: The radios' colours, none of them one of the signal's; a seventh radio starts again at the first.
LINKS: Final = (
    Paint("#2370cd", _WHITE),
    Paint("#84b9f3", _BLACK),
    Paint("#00a888", _BLACK),
    Paint("#b9b5ac", _BLACK),
    Paint("#b3459a", _WHITE),
    Paint("#56697a", _WHITE),
)
CHANGE_CHIP = LINKS[0]
#: The dark variant: ``x`` is the no-Wi-Fi mark (black would vanish), ``t`` a chart's empty part.
WIFI_STYLE = (
    ".i{color:#e8e6e1 !important;}"
    ".m{color:#a8a59e !important;}"
    ".n{background:#262624 !important;color:#a8a59e !important;}"
    ".c{background:#262624 !important;color:#e8e6e1 !important;}"
    ".t{background:#383732 !important;}"
    ".x{background:#ffffff !important;color:#111111 !important;}"
)

_TABLE = "<table role=presentation width=100% cellpadding=0"
_TEXT = f"table-layout:fixed;font-family:{FONT};font-size:11px;line-height:14px;text-align:center;"
#: A label inside a row painted in a chart's colour, which has to bring the card's own back.
_NOTE = f"<td class=n bgcolor={CARD} align=left style=color:{MUTED}"
_HOURS = 24
#: A bar's height goes from 1 to 12 steps of 6 px, from -90 dBm to -40 dBm.
_STEPS = 12
_STEP_PX = 6
_BOTTOM_DBM = -90
_SPAN_DB = 50
#: Equal hours in a row needed to write the channel, and the access point too, into their stretch.
_ROOM_FOR_CHANNEL = 3
_ROOM_FOR_NAME = 6
_NAME_CHARS = 14
#: A stretch of a few minutes still shows as a line.
_THINNEST_PERCENT = 0.6


def chip(glyph: str, paint: Paint) -> str:
    """A mark on its colour, as it stands before words.

    Args:
        glyph: The mark; empty for a plain swatch.
        paint: Its colours.
    """
    lost = " class=x" if paint.fill == INK else ""
    return (
        f'<b{lost} style="border-radius:3px;font-size:12px;background:{paint.fill};color:{paint.text}">'
        f"&nbsp;{glyph or '&nbsp;'}&nbsp;</b>"
    )


def link_paints(report: WifiReport) -> Mapping[Link, Paint]:
    """A colour per radio of the report, the same one in every speaker's card."""
    radios = sorted({link for speaker in report.speakers for link in speaker.links})
    return {link: LINKS[index % len(LINKS)] for index, link in enumerate(radios)}


def _cell_look(cell: HourCell | None, report: WifiReport) -> tuple[str, Paint] | None:
    """The mark and the colours of one hour; ``None`` for an hour the day did not have."""
    if cell is None:
        return None
    mark = MARKS[cell.state]
    if mark.paint is not None:
        return mark.glyph, mark.paint
    return mark.glyph, NO_READING if cell.median_dbm is None else LEVELS[report.limits.level(cell.median_dbm)]


def _filled(glyph: str, paint: Paint, *, row: Paint) -> str:
    """A cell that names only what its row does not already say.

    The no-Wi-Fi black turns white in the dark variant, which hangs on the class ``x`` of the row or
    the cell, so a cell never takes that row's text colour for its own.
    """
    if paint.fill == row.fill:
        return f"<td>{glyph}"
    lost = " class=x" if paint.fill == INK else ""
    text = f" style=color:{paint.text}" if glyph and (paint.text != row.text or row.fill == INK) else ""
    return f"<td bgcolor={paint.fill}{lost}{text}>{glyph}"


def window_grid(speaker: SpeakerReport, report: WifiReport) -> str:
    """Every day of the window as a row of hours, the newest first, the day's median at its end."""
    rows = "".join(_grid_row(day, report) for day in speaker.days[::-1])
    return (
        f'{_TABLE} cellspacing=2 style="{_TEXT}font-weight:bold;color:{_BLACK};">'
        f"<colgroup><col width=44><col span=24><col width=26></colgroup>{rows}{_axis()}<td>dBm</table>"
    )


def _grid_row(day: DayRow, report: WifiReport) -> str:
    looks = [_cell_look(cell, report) for cell in by_clock_hour(day.cells)]
    row = Counter(look[1] for look in looks if look is not None).most_common(1)[0][0]
    cells = "".join(f"{_NOTE}>" if look is None else _filled(*look, row=row) for look in looks)
    lost = " class=x" if row.fill == INK else ""
    text = "" if row.text == _BLACK else f" style=color:{row.text}"
    median = "&#8211;" if day.median_dbm is None else day.median_dbm
    return (
        f"<tr height=18 bgcolor={row.fill}{lost}{text}>{_NOTE}>{day_label(day.window.day, report.words)}{cells}"
        f"<td class=c bgcolor={CARD} style=color:{INK}>{median}"
    )


def day_label(day: date, words: Words) -> str:
    """A day as an axis has room for it: its name cut short and the day of the month.

    Args:
        day: The day.
        words: The language of the name.
    """
    return f"{words.say(DAY_NAMES[day.weekday()][:3])} {day.day}"


def _axis() -> str:
    clock = "".join(f"<td colspan=6>{hour}:00" for hour in range(0, _HOURS, 6))
    return f"<tr class=m align=left style=color:{MUTED}><td>{clock}"


def day_chart(day: DayRow, report: WifiReport, paints: Mapping[Link, Paint]) -> str:
    """One day as 24 columns: the hour's median as a bar, under it its mark and its channel."""
    cells, say = by_clock_hour(day.cells), report.words.say
    return (
        f'{_TABLE} cellspacing=0 style="{_TEXT}border-spacing:2px 0;">{_bars(cells, report)}</table>'
        f'{_TABLE} cellspacing=2 class=i style="{_TEXT}color:{INK};white-space:nowrap;">'
        f"<tr height=16>{_label(say('events'))}{''.join(_event(cell) for cell in cells)}"
        f"<tr height=16>{_label(say('channel'))}{_channels(cells, report, paints)}{_axis()}</table>"
    )


def _label(word: str) -> str:
    return f"<td class=m width=44 align=left style=color:{MUTED}>{word}"


def _bars(cells: Sequence[HourCell | None], report: WifiReport) -> str:
    """The bars, drawn from the top: a table row starts wherever a bar does.

    A column is an empty part that spans the rows above its bar and a bar that spans the rest, so
    no cell holds a table of its own.
    """
    bars = [_bar(cell, report) for cell in cells]
    starts = sorted({_STEPS, *(steps for steps, _ in bars if steps)}, reverse=True)
    rows: list[str] = []
    for index, (start, below) in enumerate(pairwise([*starts, 0])):
        parts = "".join(_column_part(steps, fill, starts=starts, index=index) for steps, fill in bars)
        rows.append(f"<tr class=t bgcolor={_TRACK} height={(start - below) * _STEP_PX}>{parts}")
    strong, weak = report.words.say("strong"), report.words.say("weak")
    label = f"{_NOTE} width=44 valign=top rowspan={len(starts)}>{strong}<br><br><br><br>{weak}"
    rows[0] = rows[0].replace(">", f">{label}", 1)
    return "".join(rows)


def _bar(cell: HourCell | None, report: WifiReport) -> tuple[int, str]:
    """A bar's height in steps and its colour; height 0 for an hour without a reading."""
    if cell is None or cell.median_dbm is None:
        return 0, _TRACK
    steps = round((cell.median_dbm - _BOTTOM_DBM) * _STEPS / _SPAN_DB)
    return min(max(steps, 1), _STEPS), LEVELS[report.limits.level(cell.median_dbm)].fill


def _column_part(steps: int, fill: str, *, starts: Sequence[int], index: int) -> str:
    if steps == starts[index]:
        return f"<td{_rowspan(len(starts) - index)} bgcolor={fill}>"
    if index:
        return ""
    # A column without a reading is empty all the way down.
    return f"<td{_rowspan(starts.index(steps) if steps else len(starts))}>"


def _rowspan(rows: int) -> str:
    # One row is what a cell spans without being told: a report writes hundreds, and its room is short.
    return f" rowspan={rows}" if rows > 1 else ""


def _event(cell: HourCell | None) -> str:
    if cell is None:
        return "<td>"
    mark = MARKS[cell.state]
    if mark.paint is None:
        return f"<td>{mark.glyph}"
    lost = " class=x" if cell.state == HourState.LOST else ""
    return f"<td{lost} bgcolor={mark.paint.fill} style=color:{mark.paint.text}><b>{mark.glyph}</b>"


def _channels(cells: Sequence[HourCell | None], report: WifiReport, paints: Mapping[Link, Paint]) -> str:
    links = [None if cell is None else cell.link for cell in cells]
    return "".join(_stretch(link, len(list(same)), report, paints) for link, same in groupby(links))


def _stretch(link: Link | None, hours: int, report: WifiReport, paints: Mapping[Link, Paint]) -> str:
    span = f" colspan={hours}" if hours > 1 else ""
    if link is None:
        return f"<td{span}>&#8211;"
    others = link == OTHER_LINKS
    words = "" if hours < _ROOM_FOR_CHANNEL else report.words.say("others") if others else str(link.channel)
    if hours >= _ROOM_FOR_NAME and not others:
        words += f", {escape(clip(report.access_point(link), _NAME_CHARS))}"
    return f"<td{span} bgcolor={paints[link].fill} style=color:{paints[link].text}>{words}"


def lane_table(link: Link, runs: Sequence[LinkRun], paint: Paint) -> str:
    """One radio's lane over the window: coloured while the speaker was on it."""
    total = sum(run.seconds for run in runs)
    parts = [(on, sum(run.seconds for run in same)) for on, same in groupby(runs, key=lambda run: run.link == link)]
    cells = "".join(
        f"<td width={max(seconds * 100 / total, _THINNEST_PERCENT):.1f}%{f' bgcolor={paint.fill}' if on else ''}>"
        for on, seconds in parts
    )
    row = f"<tr class=t height=14 bgcolor={_TRACK}>{cells}"
    return f"{_TABLE} cellspacing=0 style=table-layout:fixed>{row}</table>"
