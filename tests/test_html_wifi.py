"""The daily Wi-Fi report as part of an HTML mail, read back the way a mail app reads it."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from itertools import permutations
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from mail_page import Element, contrast, dark_rules, read_page, shown_colours
from wifi_samples import (
    ATTIC_5,
    DAY,
    HALL_2,
    HALL_5,
    VIENNA,
    at,
    check_failed,
    filled,
    lost,
    off_wifi,
    reading,
    refused,
    report_of,
    silent,
    troubled_report,
)

from soundtouch_watchdog.adapters.notifiers import html_wifi, html_wifi_charts
from soundtouch_watchdog.adapters.notifiers.html_mail import PAGE_BYTES, MailFooter, render_html
from soundtouch_watchdog.domain.mail_document import Document, Note, Summary, WatchdogNote
from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_report import HourState, Link, Reading, WifiReport, day_windows
from soundtouch_watchdog.domain.wifi_report_message import with_wifi_report

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

A, B, C = "F0F000000001", "F0F000000002", "F0F000000003"
FOOTER = MailFooter(host="pi", version="9.9.9", notifier="email")
NAMES = {HALL_5.bssid: "ap-hall", HALL_2.bssid: "ap-hall", ATTIC_5.bssid: "ap-attic"}
GREEN, YELLOW, ORANGE, RED = "#1f8a3b", "#f5c02c", "#ee7420", "#b3202a"
BLACK, VIOLET, GREY, LIGHT_GREY = "#1f1e1c", "#6a4ce2", "#9c9890", "#e6e4df"
TRACK = "#efede8"


def _page(report: WifiReport) -> str:
    message = with_wifi_report(None, report)
    assert message.document is not None
    return render_html(message.document, footer=FOOTER)


def _cards(page: str) -> list[Element]:
    return [table for table in read_page(page).all("table") if "st-card" in table.classes]


def _card(readings: Sequence[Reading], *, days: int = 1, last: date = DAY, **changed: Any) -> Element:
    report = report_of({A: readings}, days=days, last=last, **{"access_points": NAMES, **changed})
    [_, _, card] = _cards(_page(report))
    return card


def _charts(card: Element) -> list[Element]:
    """The bars, the rows under them, the grid, then whatever lanes there are."""
    return [table for table in card.all("table") if not table.classes or table.classes == ["i"]][1:]


def _fill(cell: Element, row: Element) -> str | None:
    return cell.fill or row.fill


def _silence(minutes: int, **changed: Any) -> list[Reading]:
    """A day on Wi-Fi with a good signal whose first ``minutes`` minutes nothing answered."""
    start = day_windows(DAY, days=1, tz=VIENNA)[0].start
    return [reading(start + minute * 60, reachable=minute >= minutes, **changed) for minute in range(1440)]


# --- what is on the page ------------------------------------------------------------------------


def test_the_page_opens_with_a_line_per_speaker_the_one_in_trouble_first_then_the_legend() -> None:
    report = report_of(
        {
            A: filled([reading(at("10:00"), signal_dbm=-50)]),
            B: filled([reading(at("10:00"), name="Speaker B", signal_dbm=-68)]),
            C: filled([reading(at("10:00"), name="Speaker C"), lost(at("10:01"))]),
        }
    )
    summary, legend, *cards = _cards(_page(report))
    rows = [" ".join(row.text.split()) for row in list(summary.all("tr"))[1:]]
    assert rows == ["Speaker C-60 dBm, good, 1 min lost", "Speaker B-68 dBm, fair", "Speaker A-50 dBm, good"]
    assert summary.text.startswith("Wi-Fi report, homeFriday 4 December")
    said = " ".join(legend.text.split())
    for words in (
        "-65 or better",
        "-66 to -70",
        "-71 to -76",
        "-77 or worse",
        "no Wi-Fi",
        "no ssh login",
        "no samples",
    ):
        assert words in said
    titles = [next(card.all("strong")).text for card in cards]
    badges = [next(span.text for span in card.all("span") if "st-badge" in span.classes) for card in cards]
    assert list(zip(titles, badges, strict=True)) == [
        ("Speaker C", "\u00d7 DROPOUTS"), ("Speaker B", "\u2713 OK"), ("Speaker A", "\u2713 OK"),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("seen", "badge"),
    [
        ([*filled([reading(at("10:00"), signal_dbm=-71)])], "WEAK SIGNAL"),
        ([*filled([reading(at("10:00"), signal_dbm=-70)])], "\u2713 OK"),
        ([refused(at("00:00") + 60 * minute) for minute in range(1440)], "NO LOGIN"),
        ([lost(at("10:00")), reading(at("10:01"), signal_dbm=-80)], "\u00d7 DROPOUTS"),
        (_silence(1440), "! NO ANSWER"),
        (_silence(15), "! NO ANSWER"),
        (_silence(14), "\u2713 OK"),
        ([lost(at("10:00", DAY)), *_silence(20)], "\u00d7 DROPOUTS"),
    ],
    ids=["weak", "fair", "no-login", "lost-and-weak", "silent-all-day", "silent-15", "silent-14", "lost-and-silent"],
)
def test_the_badge_says_the_worst_of_yesterday_in_words(seen: list[Reading], badge: str) -> None:
    assert [span.text for span in _card(seen).all("span") if "st-badge" in span.classes] == [badge]


def test_no_word_of_a_report_claims_its_day_was_yesterday() -> None:
    # Built between midnight and report_at it is about the day before yesterday.
    report = report_of({A: [reading(at("10:00")), lost(at("10:01"))]}, days=2)
    message = with_wifi_report(None, report)
    page = " ".join(read_page(_page(report)).text.split())
    assert "Friday 4 December" in page
    assert [text for text in (message.subject, message.body, page) if "yesterday" in text.lower()] == []


def test_a_day_without_wifi_shows_that_mark_in_the_summary_and_not_the_one_for_no_login() -> None:
    gone = [reading(at("23:59", date(2026, 12, 3))), *(lost(at("00:00") + 60 * i) for i in range(1440))]
    summary, _, card = _cards(_page(report_of({A: gone}, days=2)))
    [row] = list(summary.all("tr"))[1:]
    # The mark, two spaces, the name, then the words.
    assert " ".join(row.text.split()) == "\u00d7 Speaker Ano Wi-Fi, 1440 min lost"
    assert "\u00d7 no Wi-Fi" in " ".join(card.text.split())


def test_a_speaker_without_a_sample_yesterday_says_so() -> None:
    card = _card([reading(at("10:00", DAY - timedelta(days=1)))], days=2)
    assert "NO SAMPLES" in card.text
    assert "No Wi-Fi: 0 min on 4 December, 0 min in 2 days." in card.text


def test_the_figures_give_minutes_not_samples() -> None:
    before = DAY - timedelta(days=1)
    seen = [lost(at("09:00", before)), lost(at("11:00")), lost(at("11:02")), reading(at("12:00"), signal_dbm=-74)]
    card = _card([*filled(seen, days=2, every_s=120)], days=2, interval_s=120)
    assert "Weakest -74 dBm. No Wi-Fi: 4 min on 4 December, 6 min in 2 days." in card.text


def test_a_speaker_that_was_silent_all_day_says_so_everywhere_a_reader_looks() -> None:
    page = _page(report_of({A: _silence(1440), B: _silence(0, name="Speaker B", signal_dbm=-62)}))
    summary, _legend, first, second = _cards(page)
    rows = [" ".join(row.text.split()) for row in list(summary.all("tr"))[1:]]
    assert rows == ["Speaker A-60 dBm, good, ! 1440 min no answer", "Speaker B-62 dBm, good"]
    badge = next(span for span in first.all("span") if "st-badge" in span.classes)
    assert f"background:{VIOLET}" in badge.attrs["style"]
    assert (
        "No Wi-Fi: 0 min on 4 December, 0 min in 1 day. No answer: 1440 min on 4 December, 1440 min in 1 day."
        in first.text
    )
    assert "No answer" not in second.text
    assert "Wi-Fi report: 0 dropouts, 1440 min without an answer on 2026-12-04" in read_page(page).text


def test_one_silent_minute_is_in_the_figures_though_the_badge_stays_ok() -> None:
    card = _card(_silence(1))
    assert "No answer: 1 min on 4 December, 1 min in 1 day." in card.text
    assert "\u2713 OK" in card.text


def test_a_speaker_cut_to_a_short_card_still_says_it_did_not_answer() -> None:
    report = report_of({A: _silence(1440)})
    [_, _, card] = [read_page(section) for section in html_wifi.wifi_sections(report, room=5000)]
    text = card.text
    assert "hour by hour" not in text
    assert "! NO ANSWER" in text
    assert "No answer: 1440 min on 4 December" in text


def test_a_window_without_any_sample_asks_whether_sampling_runs() -> None:
    summary, _legend = _cards(_page(report_of({})))
    assert "is Wi-Fi sampling running?" in summary.text


# --- yesterday ----------------------------------------------------------------------------------


def _columns(bars: Element) -> list[list[tuple[int, str | None]]]:
    """Each hour's parts from the top, as (height in px, colour): rowspans laid out as a browser does."""
    rows = bars.own("tr")
    heights = [int(row.attrs["height"]) for row in rows]
    columns: list[list[tuple[int, str | None]]] = [[] for _ in range(25)]
    free_from = [0] * 25
    for index, row in enumerate(rows):
        cells = iter(row.own("td"))
        for column in range(25):
            if free_from[column] == index:
                cell = next(cells)
                free_from[column] += int(cell.attrs.get("rowspan", "1"))
                columns[column].append((sum(heights[index : free_from[column]]), _fill(cell, row)))
        assert next(cells, None) is None
    assert set(free_from) == {len(rows)}
    return columns[1:]


def test_each_hour_of_yesterday_is_a_bar_as_high_and_as_coloured_as_its_median() -> None:
    signals = {0: -30, 1: -65, 2: -66, 3: -71, 4: -77, 5: -100}
    card = _card([reading(at(f"{hour:02d}:30"), signal_dbm=dbm) for hour, dbm in signals.items()])
    columns = _columns(_charts(card)[0])
    assert columns[:7] == [
        [(72, GREEN)],
        [(36, TRACK), (36, GREEN)],
        [(36, TRACK), (36, YELLOW)],
        [(42, TRACK), (30, ORANGE)],
        [(54, TRACK), (18, RED)],
        [(66, TRACK), (6, RED)],
        [(72, TRACK)],
    ]
    assert columns[7:] == [[(72, TRACK)]] * 17


def test_under_the_bars_stand_the_hour_s_mark_and_its_channel() -> None:
    seen = [reading(at(f"{hour:02d}:00")) for hour in range(8)]
    seen += [reading(at(f"{hour:02d}:00"), link=HALL_2) for hour in range(8, 12)]
    seen += [lost(at("12:00")), silent(at("13:00")), reading(at("14:00"), outcome=SshOutcome.REFUSED, link=None)]
    card = _card(seen)
    events, channels, axis = _charts(card)[1].own("tr")
    marks = [(cell.text, _fill(cell, events)) for cell in events.own("td")[1:]]
    assert marks[7:16] == [
        ("", None), ("\u21c4", None), ("", None), ("", None), ("", None), ("\u00d7", BLACK), ("!", VIOLET), ("?", GREY),
        ("\u2013", LIGHT_GREY),
    ]  # fmt: skip
    stretches = [(cell.text, cell.attrs.get("colspan")) for cell in channels.own("td")[1:]]
    assert stretches == [("60, ap-hall", "8"), ("6", "4"), ("\u2013", None), ("", None), ("\u2013", "10")]
    assert [cell.text for cell in axis.own("td")] == ["", "0:00", "6:00", "12:00", "18:00"]


# --- the window ---------------------------------------------------------------------------------


def test_the_grid_has_a_row_per_day_newest_first_with_marks_over_colours_and_medians() -> None:
    before = DAY - timedelta(days=1)
    seen = [reading(at("00:00", before), signal_dbm=-80), lost(at("01:00", before))]
    seen += [reading(at("00:00")), reading(at("01:00"), signal_dbm=-68, link=ATTIC_5), silent(at("02:00"))]
    seen += [reading(at("03:00"), outcome=SshOutcome.HOSTKEY, link=None, signal_dbm=None)]
    grid = _charts(_card(seen, days=2))[2]
    first, second, axis = grid.own("tr")
    looks = [[(cell.text, _fill(cell, row)) for cell in row.own("td")] for row in (first, second)]
    assert [look[0][0] for look in looks] == ["Fri 4", "Thu 3"]
    assert [len(look) for look in looks] == [26, 26]
    dash = ("\u2013", LIGHT_GREY)
    assert looks[0][1:6] == [("", GREEN), ("\u21c4", YELLOW), ("!", VIOLET), ("?", GREY), dash]
    assert looks[1][1:4] == [("", RED), ("\u00d7", BLACK), dash]
    assert [look[-1][0] for look in looks] == ["-60", "-80"]
    assert axis.text.endswith("dBm")


@pytest.mark.parametrize(
    ("last", "hour"), [(date(2026, 3, 29), 2), (date(2026, 10, 25), None)], ids=["clock-forward", "clock-back"]
)
def test_a_day_the_clock_changed_keeps_24_columns_under_the_right_hours(last: date, hour: int | None) -> None:
    start, end = (day_windows(last, days=1, tz=VIENNA)[0].start, day_windows(last, days=1, tz=VIENNA)[0].end)
    seen = [reading(ts) for ts in range(start, end, 3600)] + [lost(at("18:30", last))]
    grid = _charts(_card(sorted(seen, key=lambda r: r.ts), last=last))[2]
    row = grid.own("tr")[0]
    cells = row.own("td")[1:-1]
    assert len(cells) == 24
    assert [index for index, cell in enumerate(cells) if cell.text == "\u00d7"] == [18]
    assert [index for index, cell in enumerate(cells) if _fill(cell, row) == "#fbfbfa"] == (
        [] if hour is None else [hour]
    )


def test_the_dark_variant_never_loses_a_day_full_of_dropouts() -> None:
    # The black of "no Wi-Fi" turns white in the dark: the row's class says so, and marks beside it keep theirs.
    seen = [lost(at(f"{hour:02d}:00")) for hour in range(20)] + [silent(at("21:00"))]
    row = _charts(_card(seen))[2].own("tr")[0]
    assert (row.fill, row.classes) == (BLACK, ["x"])
    assert row.own("td")[22].attrs["style"] == "color:#fff"


# --- channel and access point -------------------------------------------------------------------


def _hourly(links: Sequence[Link], **changed: Any) -> list[Reading]:
    start = day_windows(DAY, days=1, tz=VIENNA)[0].start
    return [
        reading(start + hour * 3600 + minute * 60, link=links[hour * len(links) // 24], **changed)
        for hour in range(24)
        for minute in range(0, 60, 5)
    ]


def test_a_speaker_that_moved_gets_a_lane_per_radio_with_its_share_and_the_changes_counted() -> None:
    card = _card(_hourly([HALL_5, HALL_5, HALL_2, ATTIC_5]))
    text = " ".join(card.text.split())
    assert "Channel and access point, last 1 day: 2 changes" in text
    assert "Channel 60 5 GHz, access point ap-hall, 50% of the day" in text
    assert "Channel 6 2.4 GHz, access point ap-hall, 25% of the day" in text
    lanes = _charts(card)[3:]
    widths = [
        [(cell.attrs["width"], _fill(cell, lane.own("tr")[0])) for cell in lane.own("tr")[0].own("td")]
        for lane in lanes
    ]
    assert widths == [
        [("50.0%", "#2370cd"), ("50.0%", TRACK)],
        [("50.0%", TRACK), ("25.0%", "#84b9f3"), ("25.0%", TRACK)],
        [("75.0%", TRACK), ("25.0%", "#00a888")],
    ]


def test_a_speaker_on_one_radio_gets_a_line_instead_of_a_lane() -> None:
    card = _card(_hourly([HALL_5]))
    assert "no changes" in card.text
    assert "Channel 60 (5 GHz, ap-hall), all the time it is known" in card.text
    assert len(_charts(card)) == 3


def test_a_radio_has_the_same_colour_in_every_card() -> None:
    report = report_of({A: _hourly([HALL_2, ATTIC_5]), B: _hourly([ATTIC_5, HALL_5], name="Speaker B")})
    fills = [
        [cell.fill for lane in _charts(card)[3:] for cell in lane.all("td") if cell.fill]
        for card in _cards(_page(report))[2:]
    ]
    assert sorted(fills) == [["#00a888", "#2370cd"], ["#84b9f3", "#00a888"]]


def test_a_radio_without_a_name_is_shown_by_its_last_byte() -> None:
    assert "Channel 60 (5 GHz, ..1c)" in _card(_hourly([HALL_5]), access_points={}).text


def _ten_minutes_on_another(hours: range, *, days: int = 7) -> list[Reading]:
    """Every minute of ``days`` days on channel 60, but for ten minutes on channel 6 in each of ``hours``."""
    start = day_windows(DAY, days=days, tz=VIENNA)[0].start
    return [
        reading(start + minute * 60, link=HALL_2 if minute // 60 % 24 in hours and minute % 60 < 10 else HALL_5)
        for minute in range(days * 1440)
    ]


@pytest.mark.parametrize(
    ("hours", "changes", "most", "least"),
    [(range(8, 11), 42, 98, 2), (range(8, 12), 56, 97, 3), (range(24), 335, 83, 17)],
    ids=["every-stretch-kept", "drawn-by-the-hour", "every-hour"],
)
def test_short_stays_on_a_second_radio_are_named_with_their_share(
    hours: range, changes: int, most: int, least: int
) -> None:
    card = _card(_ten_minutes_on_another(hours), days=7)
    text = " ".join(card.text.split())
    assert f"last 7 days: {changes} changes" in text
    assert "all the time" not in text
    assert f"Channel 60 5 GHz, access point ap-hall, {most}% of the 7 days" in text
    assert f"Channel 6 2.4 GHz, access point ap-hall, {least}% of the 7 days" in text


def test_a_radio_too_short_to_draw_says_so_and_on_how_many_days_it_was_used() -> None:
    drawn = _card(_ten_minutes_on_another(range(8, 11)), days=7)
    thinned = _card(_ten_minutes_on_another(range(8, 12)), days=7)
    words = "3% of the 7 days, on 7 of 7 days, each time too short to draw"
    assert (len(_charts(drawn)[3:]), "too short" in drawn.text, "drawn coarser" in drawn.text) == (2, False, False)
    assert (len(_charts(thinned)[3:]), words in thinned.text, "drawn coarser" in thinned.text) == (1, True, True)
    # The days stand right under the lane they belong to.
    lanes = thinned.text.split("56 changes")[1].split("What happened")[0]
    assert lanes.index("97% of the 7 days") < lanes.index("Sat 28") < lanes.index("Channel 6 ")


def test_a_radio_used_for_a_moment_leaves_no_radio_with_all_of_the_time() -> None:
    start = day_windows(DAY, days=7, tz=VIENNA)[0].start
    card = _card([reading(start + m * 60, link=HALL_2 if m == 600 else HALL_5) for m in range(7 * 1440)], days=7)
    assert "over 99% of the 7 days" in card.text
    assert "under 1% of the 7 days" in card.text


def _week(untold: Callable[[int], Reading], days: range, *, moves: bool = False) -> list[Reading]:
    """Seven days, a sample a minute; on ``days`` each is ``untold``; ``moves`` changes the radio every 20 minutes."""
    start = day_windows(DAY, days=7, tz=VIENNA)[0].start
    return [
        untold(start + minute * 60)
        if minute // 1440 in days
        else reading(start + minute * 60, link=HALL_2 if moves and minute // 20 % 3 == 2 else HALL_5)
        for minute in range(7 * 1440)
    ]


def _no_login(ts: int) -> Reading:
    return reading(ts, outcome=SshOutcome.REFUSED, link=None, signal_dbm=None)


@pytest.mark.parametrize("untold", [lost, _no_login], ids=["unplugged", "no-login"])
def test_two_days_that_tell_no_channel_count_for_none(untold: Callable[[int], Reading]) -> None:
    card = _card(_week(untold, range(3, 5)), days=7)
    assert "Channel 60 (5 GHz, ap-hall), all the time it is known: 71% of the 7 days" in card.text


def test_the_channel_note_names_every_reason_of_the_speaker_and_no_other() -> None:
    week = _week(off_wifi, range(3, 4), moves=True)
    gone = [each for each in week if not 4 * 1440 <= (each.ts - week[0].ts) // 60 < 5 * 1440]
    # Two minutes without a login stay with the radio around them: no channel is unknown for those.
    seen = [_no_login(each.ts) if (each.ts - week[0].ts) // 60 in (100, 101) else each for each in gone]
    text = " ".join(_card(seen, days=7).text.split())
    assert "No channel is known for the other 29%: not on Wi-Fi or no samples." in text


def test_what_came_before_the_days_is_no_reason_for_a_channel_unknown_in_them() -> None:
    week = _week(off_wifi, range(3, 5), moves=True)
    text = " ".join(_card([_no_login(week[0].ts - 60), *week], days=7).text.split())
    assert "No channel is known for the other 29%: not on Wi-Fi." in text


def _unnamed(ts: int) -> Reading:
    return reading(ts, link=None)


def _silent_unnamed(ts: int) -> Reading:
    return replace(silent(ts), link=None)


@pytest.mark.parametrize(
    ("untold", "why"),
    [
        (lost, "no Wi-Fi"),
        (off_wifi, "not on Wi-Fi"),
        (_no_login, "no ssh login"),
        (check_failed, "failed checks"),
        (_unnamed, "answers that named no channel"),
        (_silent_unnamed, "answers that named no channel"),
    ],
    ids=["unplugged", "no-network", "no-login", "check-failed", "unnamed", "silent-unnamed"],
)
def test_two_days_that_tell_no_channel_leave_the_lanes_blank_and_the_rest_explained(
    untold: Callable[[int], Reading], why: str
) -> None:
    readings = _week(untold, range(3, 5), moves=True)
    card = _card(readings, days=7)
    text = " ".join(card.text.split())
    assert "Channel 60 5 GHz, access point ap-hall, 48% of the 7 days" in text
    assert "Channel 6 2.4 GHz, access point ap-hall, 24% of the 7 days" in text
    assert f"No channel is known for the other 29%: {why}." in text
    [lane] = _charts(card)[3:]
    cells = [(cell.attrs["width"], _fill(cell, lane.own("tr")[0])) for cell in lane.own("tr")[0].own("td")]
    assert cells == [("42.9%", "#2370cd"), ("28.6%", TRACK), ("28.6%", "#2370cd")]


@pytest.mark.parametrize("moves", [False, True], ids=["one-radio", "moving"])
def test_the_page_counts_the_same_time_on_a_radio_as_the_text_counts_samples(*, moves: bool) -> None:
    [speaker] = report_of({A: _week(lost, range(3, 5), moves=moves)}, days=7).speakers
    samples: Counter[Link] = Counter()
    for day in speaker.days:
        samples.update({share.link: share.samples for share in day.links})
    assert {run.link: run.seconds for run in speaker.radio_time} == {link: 60 * n for link, n in samples.items()}


def test_past_six_radios_the_least_used_are_named_without_a_lane() -> None:
    radios = [Link(f"00:00:5e:00:53:{index:02x}", 5180) for index in range(8)]
    card = _card(_hourly(radios))
    assert len(_charts(card)[3:]) == 6
    assert "Also used: channel 36 (5 GHz, ..06) 12%, channel 36 (5 GHz, ..07) 12%." in card.text


def test_an_hour_on_radios_past_the_twelfth_names_no_channel_below_yesterday_s_chart() -> None:
    radios = [Link(f"00:00:5e:00:53:{index:02x}", 5300) for index in range(14)]
    start = day_windows(DAY, days=1, tz=VIENNA)[0].start
    early = [reading(start + 60 * index, link=link) for index, link in enumerate(radios)]
    later = [reading(start + 3600 + 60 * minute, link=radios[13]) for minute in range(10 * 60)]
    card = _card([*early, *later])
    assert "-482" not in card.text
    assert "others" in [cell.text for cell in _charts(card)[1].all("td")]
    assert "Other channels 42% of the day" in " ".join(card.text.split())


# --- what happened ------------------------------------------------------------------------------


def _happened(card: Element) -> list[str]:
    said: list[str] = []
    for div in card.all("div"):
        lines = [""]
        for child in div.children:
            if isinstance(child, Element) and child.tag == "br":
                lines.append("")
            else:
                lines[-1] += child if isinstance(child, str) else child.text
        said += [" ".join(line.split()) for line in lines]
    return said[said.index("What happened") + 1 :]


def test_a_day_tells_its_spells_and_changes_in_order_and_names_what_changed() -> None:
    seen = [
        reading(at("01:00")), lost(at("02:00")), silent(at("02:05")), lost(at("02:14")), reading(at("02:20")),
        reading(at("03:00"), link=ATTIC_5), reading(at("04:00"), link=HALL_2),
        reading(at("05:00"), link=HALL_2, reachable=False), reading(at("05:01"), link=HALL_2),
        reading(at("06:00"), outcome=SshOutcome.REFUSED, link=None, error="ssh refused <b>"),
    ]  # fmt: skip
    assert _happened(_card(seen)) == [
        "Friday 4 December",
        "\u00d7 02:00 to 02:14: no Wi-Fi for 2 min, on Wi-Fi but no answer for 1 min",
        "\u21c4 03:00: changed access point, ap-hall to ap-attic; still channel 60",
        "\u21c4 04:00: changed from channel 60 (5 GHz, ap-attic) to channel 6 (2.4 GHz, ap-hall)",
        "! 05:00: on Wi-Fi but no answer for 1 min",
        "? 06:00: no ssh login, ssh refused <b>",
    ]


def test_three_changes_a_day_are_told_in_one_line() -> None:
    seen = [reading(at(f"{8 + index:02d}:00"), link=[HALL_5, HALL_2][index % 2]) for index in range(4)]
    assert _happened(_card(seen))[1] == (
        "\u21c4 09:00 to 11:00: 3 changes, between channel 60 (5 GHz, ap-hall) and channel 6 (2.4 GHz, ap-hall)"
    )


def test_a_day_tells_eight_lines_and_counts_the_rest() -> None:
    lines = _happened(_card([*filled(lost(at(f"{hour:02d}:00")) for hour in range(11))]))
    assert len(lines) == 1 + 8 + 1
    assert lines[-1] == "+3 more"


def test_the_same_login_error_is_told_once_and_then_pointed_at() -> None:
    before = DAY - timedelta(days=1)
    error = "the host key changed, run: ssh-keygen -R 192.0.2.21"
    seen = [reading(at("08:00", day), outcome=SshOutcome.HOSTKEY, link=None, error=error) for day in (before, DAY)]
    lines = _happened(_card(seen, days=2))
    assert lines[1] == f"? 08:00: no ssh login, {error}"
    assert lines[3] == "? 08:00: no ssh login, as above"


def test_a_quiet_week_says_so() -> None:
    week = [*filled(_hourly([HALL_5]), days=7)]
    assert "No errors and no change of access point in 7 days." in _card(week, days=7).text


# --- a day little is known of --------------------------------------------------------------------


def _all_day(each: Callable[[int], Reading], *, day: date = DAY) -> list[Reading]:
    start = at("00:00", day)
    return [each(start + 60 * minute) for minute in range(1440)]


def _badge(card: Element) -> str:
    return next(span.text for span in card.all("span") if "st-badge" in span.classes)


def _key_changed_at_five_past() -> list[Reading]:
    return [reading(each.ts) if each.ts < at("00:05") else each for each in _all_day(refused)]


@pytest.mark.parametrize(
    ("seen", "badge", "told"),
    [
        (_key_changed_at_five_past(), "NO LOGIN", "1435 min no login"),
        (_all_day(refused), "NO LOGIN", "1440 min no login"),
        (_all_day(check_failed), "CHECK FAILED", "1440 min check failed"),
        (
            [*_all_day(refused)[:700], *_all_day(check_failed)[700:]],
            "CHECK FAILED",
            "700 min no login, 740 min check failed",
        ),
        ([reading(at(clock)) for clock in ("08:00", "12:01", "17:07")], "NO SAMPLES", "1437 min no samples"),
        ([*_all_day(refused)[:900], *_all_day(reading)[1380:]], "NO LOGIN", "900 min no login, 480 min no samples"),
    ],
    ids=["key-changed", "no-login-all-day", "check-failed-all-day", "more-checks", "three-samples", "both"],
)
def test_a_day_little_is_known_of_does_not_read_as_healthy(seen: list[Reading], badge: str, told: str) -> None:
    summary, _, card = _cards(_page(report_of({A: seen})))
    [row] = list(summary.all("tr"))[1:]
    assert _badge(card) == badge
    assert " ".join(row.text.split()).endswith(f"mostly unknown, {told}")
    assert "mostly unknown" in card.text
    assert "good" not in card.text.partition("The day")[0].partition("No Wi-Fi")[0].replace("Where it is known", "")
    assert "No errors and no change" not in card.text


def test_a_check_that_failed_is_never_told_as_a_failed_login() -> None:
    week = [each for back in (1, 0) for each in _all_day(check_failed, day=DAY - timedelta(days=back))]
    page = _page(report_of({A: week}, days=2))
    _, legend, card = _cards(page)
    assert "\u25b3 the check failed, signal unknown" in " ".join(legend.text.split())
    assert "Check failed: 1440 min on 4 December, 2880 min in 2 days." in card.text
    assert _happened(card) == [
        "Friday 4 December",
        "\u25b3 00:00: the check failed, sh: iw: not found",
        "Thursday 3 December",
        "\u25b3 00:00: the check failed, as above",
    ]
    assert not [words for words in ("NO LOGIN", "No login", "no ssh login", "?") if words in card.text]


def test_an_error_is_pointed_at_only_above_a_line_of_its_own_kind() -> None:
    before = at("08:00", DAY - timedelta(days=1))
    same = [replace(check_failed(before), error="broken"), replace(refused(at("08:00")), error="broken")]
    told = [line for line in _happened(_card([*filled(same, days=2)], days=2)) if "08:00" in line]
    assert told == ["? 08:00: no ssh login, broken", "\u25b3 08:00: the check failed, broken"]


def test_a_day_with_two_unknown_hours_is_not_ok_and_keeps_its_signal() -> None:
    all_but = _all_day(reading)[119:]
    told, _, quiet = _cards(_page(report_of({A: all_but})))
    assert "119 min no samples" in told.text
    assert _badge(quiet) == "\u2713 OK"
    assert "No samples: 119 min on 4 December, 119 min in 1 day." in quiet.text
    assert "No errors and no change of access point in 1 day." in quiet.text
    summary, _, card = _cards(_page(report_of({A: all_but[1:]})))
    [row] = list(summary.all("tr"))[1:]
    assert _badge(card) == "NO SAMPLES"
    assert " ".join(row.text.split()).endswith("-60 dBm, good, 120 min no samples")
    assert "No samples: 120 min on 4 December, 120 min in 1 day." in card.text
    assert "Where it is known" not in card.text
    assert "No errors and no change of access point in 1 day, as far as known." in card.text
    assert "Unknown:" not in card.text


def test_an_earlier_day_known_in_part_is_named_with_its_unknown_time() -> None:
    today = _all_day(reading)
    before = [_all_day(reading, day=DAY - timedelta(days=back))[180:] for back in (5, 4, 3, 2, 1)]
    clean = _card([*before[-1], *today], days=2)
    assert _badge(clean) == "\u2713 OK"
    assert (
        "No errors and no change of access point in 2 days, as far as known. Unknown: 180 min on 3 December."
        in clean.text
    )
    moved = [replace(before[-1][0], link=HALL_2), *before[-1][1:]]
    assert "Unknown: 180 min on 3 December." in _card([*moved, *today], days=2).text
    many = _card([*(each for day in before for each in day), *today], days=6)
    assert "180 min on 3 December, 180 min on 2 December, 180 min on 1 December and on 2 more days." in many.text


def test_the_figures_name_only_the_unknown_time_the_day_itself_had() -> None:
    before = _all_day(refused, day=DAY - timedelta(days=1))
    card = _card([*before, *_all_day(reading)[120:]], days=2)
    assert "No samples: 120 min on 4 December, 120 min in 2 days." in card.text
    assert "No login:" not in card.text


def test_the_known_trouble_wins_over_a_few_unknown_hours() -> None:
    unknown, rest = _all_day(refused)[:180], _all_day(reading)[180:]
    off = [off_wifi(each.ts) for each in rest[:15]]
    assert _badge(_card([*unknown, *off, *rest[15:]])) == "\u25cb NOT ON WI-FI"
    assert _badge(_card([*unknown, *rest])) == "NO LOGIN"


def test_trouble_wins_over_a_day_little_is_known_of() -> None:
    unknown = _all_day(refused)
    assert _badge(_card([lost(unknown[0].ts), *unknown[1:]])) == "\u00d7 DROPOUTS"
    assert _badge(_card([*(silent(each.ts) for each in unknown[:15]), *unknown[15:]])) == "! NO ANSWER"


def test_a_window_mostly_unknown_says_what_is_known_of_it() -> None:
    week = filled([reading(at("10:00"))], days=7)
    two = _card([each for each in week if each.ts >= at("00:00", DAY - timedelta(days=1))], days=7)
    assert (
        "No errors and no change of access point in 2 days; too little is known of the other 5 days to say." in two.text
    )
    assert (
        "Too little is known of 7 days to say whether anything happened." in _card([reading(at("10:00"))], days=7).text
    )


# --- a speaker that answers without its Wi-Fi ---------------------------------------------------


def test_a_speaker_that_answers_on_no_network_is_told_as_that_everywhere_on_the_page() -> None:
    summary, legend, card = _cards(_page(report_of({A: _all_day(off_wifi)})))
    [row] = list(summary.all("tr"))[1:]
    assert " ".join(row.text.split()) == "\u25cb Speaker Anot on Wi-Fi, \u25cb 1440 min not on Wi-Fi"
    assert _badge(card) == "\u25cb NOT ON WI-FI"
    assert "Not on Wi-Fi: 1440 min on 4 December, 1440 min in 1 day." in card.text
    assert "answered, not on Wi-Fi" in legend.text
    assert _happened(card) == [
        "Friday 4 December",
        "\u25cb 00:00: answered, but not on Wi-Fi, 1440 min in all",
    ]
    assert not [words for words in ("NO LOGIN", "signal unknown", "no ssh login") if words in card.text]


def _mix(shares: Mapping[HourState, int]) -> list[Reading]:
    """A day without a signal reading, its states one after the other for so many minutes each."""
    each: dict[HourState, Callable[[int], Reading]] = {
        HourState.LOST: lost,
        HourState.SILENT: lambda ts: replace(silent(ts), signal_dbm=None),
        HourState.OFF_WIFI: off_wifi,
        HourState.OK: lambda ts: reading(ts, signal_dbm=None),
        HourState.NO_LOGIN: refused,
        HourState.CHECK_FAILED: check_failed,
    }
    states = [state for state, minutes in shares.items() for _ in range(minutes)]
    start = at("00:00")
    return [each[state](start + 60 * index) for index, state in enumerate(states) if state in each]


_TOLD = [state for state in HourState if state is not HourState.CHANGED]
#: What may stand beside a badge on a day without a signal reading.
_WORDS_BESIDE = {
    "\u00d7 DROPOUTS": {"no Wi-Fi", "not on Wi-Fi", "signal unknown", "mostly unknown"},
    "! NO ANSWER": {"not on Wi-Fi", "signal unknown", "mostly unknown"},
    "\u25cb NOT ON WI-FI": {"not on Wi-Fi"},
    "SIGNAL UNKNOWN": {"signal unknown"},
    "NO LOGIN": {"mostly unknown", "signal unknown"},
    "CHECK FAILED": {"mostly unknown", "signal unknown"},
    "NO SAMPLES": {"mostly unknown", "signal unknown"},
}
_SWATCHES = {"no Wi-Fi": "\u00d7", "not on Wi-Fi": "\u25cb", "signal unknown": ""}


@pytest.mark.parametrize("minutes", [(1439, 1, 0), (1420, 20, 0), (800, 640, 0), (700, 400, 340), (1405, 20, 15)])
@pytest.mark.parametrize("last", _TOLD)
def test_the_words_of_a_day_without_a_signal_never_contradict_its_badge(
    last: HourState, minutes: tuple[int, int, int]
) -> None:
    for first, second in permutations([state for state in _TOLD if state is not last], 2):
        shares = dict(zip((first, second, last), minutes, strict=True))
        if not (seen := _mix(shares)):
            continue
        summary, _, card = _cards(_page(report_of({A: seen})))
        [row] = list(summary.all("tr"))[1:]
        mark, _, words = " ".join(row.text.split()).partition("Speaker A")
        words, badge = words.partition(",")[0], _badge(card)
        assert words in _WORDS_BESIDE[badge], shares
        assert _SWATCHES.get(words, mark.strip()) == mark.strip(), shares


def test_unknown_time_does_not_speak_for_the_signal_of_a_day_mostly_without_wifi() -> None:
    summary, *_ = _cards(_page(report_of({A: _mix({HourState.LOST: 700, HourState.NO_LOGIN: 400, HourState.OK: 340})})))
    assert "no Wi-Fi, 700 min lost" in " ".join(summary.text.split())


def test_one_refused_login_does_not_hide_a_day_on_no_network() -> None:
    seen = [refused(each.ts) if each.ts == at("10:00") else each for each in _all_day(off_wifi)]
    summary, _, card = _cards(_page(report_of({A: seen})))
    [row] = list(summary.all("tr"))[1:]
    assert (" ".join(row.text.split()), _badge(card)) == (
        "\u25cb Speaker Anot on Wi-Fi, \u25cb 1439 min not on Wi-Fi",
        "\u25cb NOT ON WI-FI",
    )


def test_a_few_minutes_on_no_network_stand_in_the_figures_only() -> None:
    some = [off_wifi(each.ts) if index < 14 else each for index, each in enumerate(_all_day(reading))]
    card = _card(some)
    assert _badge(card) == "\u2713 OK"
    assert "Not on Wi-Fi: 14 min on 4 December" in card.text


def test_a_report_without_such_a_minute_does_not_explain_it() -> None:
    page = read_page(_page(report_of({A: _all_day(reading)}))).text
    assert "not on Wi-Fi" not in page
    assert "answered, signal unknown" not in page
    assert "check failed" not in page


def test_a_login_that_named_no_signal_is_not_told_as_a_failed_one() -> None:
    _, legend, card = _cards(_page(report_of({A: _all_day(lambda ts: reading(ts, link=None, signal_dbm=None))})))
    assert _badge(card) == "SIGNAL UNKNOWN"
    assert "answered, signal unknown" in legend.text


def test_a_login_error_is_pointed_at_only_when_the_page_shows_it_above() -> None:
    before = DAY - timedelta(days=1)
    error = "the host key changed, run: ssh-keygen -R 192.0.2.21"
    drops = {at(f"{hour:02d}:00") for hour in range(10)}
    newest = [lost(each.ts) if each.ts in drops else each for each in _all_day(reading)]
    failed = replace(refused(at("11:40")), error=error)
    seen = [*_all_day(reading, day=before), *newest]
    seen = [failed if each.ts == failed.ts else each for each in seen]
    first = replace(failed, ts=at("08:00", before))
    seen = [first if each.ts == first.ts else each for each in seen]
    lines = _happened(_card(seen, days=2))
    assert "+3 more" in lines
    assert lines[-1] == f"? 08:00: no ssh login, {error}"


# --- safe in a mail app -------------------------------------------------------------------------


def _eight(trouble: int, *, days: int = 7) -> WifiReport:
    return troubled_report(range(8), trouble=trouble, days=days, access_points=NAMES)


def test_every_text_reads_on_its_background_in_light_and_dark() -> None:
    page = _page(_eight(50))
    root = read_page(page)
    rules = dark_rules(page)
    assert {"i", "n", "c", "t", "x", "st-card", "st-ink", "st-muted", "st-page"} <= rules.keys()
    light, dark = shown_colours(root, dark={}), shown_colours(root, dark=rules)
    assert len(light) > 12
    assert ("#111111", "#ffffff") in dark
    poor = {pair: round(contrast(*pair), 2) for pair in light | dark if contrast(*pair) < 4.5}
    assert poor == {}


def test_every_colour_a_chart_can_use_reads_with_its_text() -> None:
    marks = [mark.paint for mark in html_wifi_charts.MARKS.values() if mark.paint is not None]
    for paint in (*html_wifi_charts.LEVELS.values(), *html_wifi_charts.LINKS, *marks):
        assert contrast(paint.fill, paint.text) >= 4.5, paint


def test_no_radio_has_a_colour_of_the_signal_or_of_a_mark() -> None:
    signal = {paint.fill for paint in html_wifi_charts.LEVELS.values()}
    marks = {mark.paint.fill for mark in html_wifi_charts.MARKS.values() if mark.paint is not None}
    assert not {paint.fill for paint in html_wifi_charts.LINKS} & (signal | marks)


def test_the_report_fetches_nothing_runs_nothing_and_is_ascii() -> None:
    report = replace(_eight(50), site="M\u00fchle")
    page = _page(report)
    for tag in ("<img", "<svg", "<script", "<link", "url("):
        assert tag not in page
    assert "M&#252;hle" in page
    for module in (html_wifi, html_wifi_charts):
        assert module.__file__ is not None
        assert Path(module.__file__).read_bytes().isascii()


def test_names_from_outside_cannot_add_markup() -> None:
    hostile = '<img src=x onerror="a">'
    seen = [*_hourly([HALL_5, ATTIC_5], name=hostile)]
    names: Mapping[str, str] = {HALL_5.bssid: hostile, ATTIC_5.bssid: hostile}
    page = _page(report_of({A: seen}, access_points=names, site=hostile))
    assert "<img" not in page
    assert list(read_page(page).all("img")) == []


# --- the size of the page -----------------------------------------------------------------------


def _drawn(page: str) -> int:
    return page.count("hour by hour")


def test_a_usual_week_of_eight_speakers_is_told_in_full() -> None:
    page = _page(_eight(2))
    assert len(page.encode()) < PAGE_BYTES
    assert _drawn(page) == 8


@pytest.mark.parametrize(("speakers", "days"), [(10, 7), (7, 14)])
def test_a_quiet_window_of_as_many_speakers_as_the_docs_name_keeps_every_chart(speakers: int, days: int) -> None:
    page = _page(troubled_report(range(speakers), trouble=2, days=days, access_points=NAMES))
    assert len(page.encode()) < PAGE_BYTES
    assert _drawn(page) == speakers


def test_a_bad_week_of_eight_speakers_keeps_every_chart_under_the_size() -> None:
    # A tenth of all hours in trouble, of every kind: seventeen a week for each speaker.
    page = _page(_eight(10))
    assert len(page.encode()) < PAGE_BYTES
    assert _drawn(page) == 8


@pytest.mark.parametrize("days", [7, 14])
def test_the_worst_week_stays_under_the_size_and_every_speaker_keeps_a_card(days: int) -> None:
    report = _eight(100, days=days)
    page = _page(report)
    assert len(page.encode()) < PAGE_BYTES
    cards = _cards(page)[2:]
    assert [next(card.all("strong")).text for card in cards] == [speaker.name for speaker in report.speakers]
    drawn = ["hour by hour" in card.text for card in cards]
    # The first ones, which need attention most, keep their charts.
    assert drawn == sorted(drawn, reverse=True)
    assert 3 <= sum(drawn) < 8
    assert "its hours are in the plain text of this mail" in cards[-1].text


def test_beside_a_huge_digest_the_report_gives_way_and_says_how_many_it_left_out() -> None:
    lines = tuple(f"note {index} {'x' * 100}" for index in range(450))
    digest = Document(
        title="t", summary=Summary(site="home"), blocks=(WatchdogNote(lines=lines, trouble=False), Note(("x",)))
    )
    both = with_wifi_report(None, _eight(100)).document
    assert both is not None
    page = render_html(digest.followed_by(both, title="t"), footer=FOOTER)
    assert len(page.encode()) < PAGE_BYTES
    assert "more speakers left out here" in page
    assert "To stop these parts reaching email" in page


def test_a_page_without_a_report_has_no_size_to_keep() -> None:
    document = Document(title="t", summary=Summary(site="home"), blocks=(Note(("x" * PAGE_BYTES,)),))
    assert len(render_html(document, footer=FOOTER)) > PAGE_BYTES
