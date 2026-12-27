"""The fold from stored samples to the daily report's records."""

from __future__ import annotations

import tracemalloc
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from wifi_samples import (
    ATTIC_5,
    DAY,
    HALL_2,
    HALL_5,
    SPEAKER,
    at,
    check_failed,
    folded,
    lost,
    off_wifi,
    reading,
    refused,
    rules,
    silent,
)

from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_fold import RUNS_KEPT, fold_speaker, ranked
from soundtouch_watchdog.domain.wifi_report import (
    OTHER_LINKS,
    HourState,
    Link,
    LinkRun,
    LinkShare,
    Reading,
    SignalLevel,
    SignalLimits,
    by_clock_hour,
    coarser_runs,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from soundtouch_watchdog.domain.wifi_report import SpeakerReport

SPRING, AUTUMN = date(2026, 3, 29), date(2026, 10, 25)
DAY_BEFORE = DAY - timedelta(days=1)


@pytest.mark.parametrize(
    ("changed", "state", "on_no_network", "signal"),
    [
        ({"outcome": SshOutcome.LOST}, HourState.LOST, True, -60),
        ({"connected": False}, HourState.OFF_WIFI, True, None),
        ({"reachable": False}, HourState.SILENT, False, -60),
        ({"outcome": SshOutcome.REFUSED}, HourState.NO_LOGIN, False, -60),
        ({"outcome": SshOutcome.UNUSABLE}, HourState.CHECK_FAILED, False, -60),
        ({}, HourState.OK, False, -60),
    ],
)
def test_a_sample_says_whether_its_radio_and_signal_are_in_use(
    changed: dict[str, Any], state: HourState, *, on_no_network: bool, signal: int | None
) -> None:
    seen = reading(at("08:00"), **changed)
    assert (seen.state, seen.on_no_network, seen.signal_in_use) == (state, on_no_network, signal)


# --- one hour, one state ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seen", "state"),
    [
        ([], HourState.NO_SAMPLES),
        ([reading(at("08:00"))], HourState.OK),
        ([reading(at("08:00")), reading(at("08:01"), outcome=SshOutcome.REFUSED, link=None)], HourState.NO_LOGIN),
        (
            [
                reading(at("08:00")),
                reading(at("08:01"), outcome=SshOutcome.REFUSED, link=None),
                reading(at("08:02"), link=ATTIC_5),
            ],
            HourState.CHANGED,
        ),
        ([reading(at("08:00")), reading(at("08:01"), link=ATTIC_5), silent(at("08:02"))], HourState.SILENT),
        ([silent(at("08:00")), lost(at("08:01")), reading(at("08:02"))], HourState.LOST),
        ([reading(at("08:00")), check_failed(at("08:01"))], HourState.CHECK_FAILED),
        ([check_failed(at("08:00")), refused(at("08:01"))], HourState.NO_LOGIN),
    ],
    ids=["none", "ok", "no-login", "changed", "silent", "lost", "check-failed", "check-and-login-failed"],
)
def test_a_cell_shows_the_worst_thing_its_hour_held(seen: list[Reading], state: HourState) -> None:
    # The first sample of the day keeps the speaker in the report when the hour under test has none.
    cells = folded([reading(at("00:00")), *seen]).last_day.cells
    assert cells[8].state == state
    assert (cells[8].hour, cells[7].state, cells[9].state) == (8, HourState.NO_SAMPLES, HourState.NO_SAMPLES)


@pytest.mark.parametrize(
    ("outcome", "counted"),
    [(SshOutcome.HOSTKEY, (1, 0)), (SshOutcome.REFUSED, (1, 0)), (SshOutcome.UNUSABLE, (0, 1))],
)
def test_a_check_that_told_nothing_is_never_a_dropout(outcome: SshOutcome, counted: tuple[int, int]) -> None:
    day = folded([reading(at("08:00"), outcome=outcome, link=None, reachable=False, error="no route")]).last_day
    assert (day.lost, day.silent, (day.no_login, day.check_failed)) == (0, 0, counted)
    assert [(failed.error, failed.at) for failed in day.failures] == [("no route", "08:00")]


def test_a_failed_check_is_unknown_time_beside_that_without_a_login() -> None:
    seen = [refused(at("08:00")), *(check_failed(at("09:00") + 60 * minute) for minute in range(2))]
    day = folded(seen).last_day
    assert (day.time.no_login, day.time.check_failed) == (60, 120)
    assert day.time.unknown == day.window.seconds
    assert [(failed.at, failed.error) for failed in day.failures] == [
        ("08:00", "login refused"),
        ("09:00", "sh: iw: not found"),
    ]


def test_the_days_first_login_error_is_kept_whole_and_safe() -> None:
    fix = "host key changed; run: ssh-keygen -R 192.0.2.21 " + "x" * 340
    seen = [
        reading(at("08:00"), outcome=SshOutcome.HOSTKEY, link=None, error=f"{fix}{chr(27)}"),
        reading(at("08:01"), outcome=SshOutcome.REFUSED, link=None, error="another"),
    ]
    assert [failed.error for failed in folded(seen).last_day.failures] == [fix]


def test_a_login_error_without_text_names_its_kind() -> None:
    [failed] = folded([reading(at("08:00"), outcome=SshOutcome.REFUSED, error=None)]).last_day.failures
    assert failed.error == "refused"


# --- the signal ---------------------------------------------------------------------------------


@given(st.lists(st.integers(min_value=-110, max_value=0), min_size=1, max_size=60))
def test_the_median_is_the_weaker_middle_reading(signals: list[int]) -> None:
    seen = [reading(at("08:00") + 60 * i, signal_dbm=dbm) for i, dbm in enumerate(signals)]
    day = folded(seen).last_day
    ordered = sorted(signals)
    assert day.median_dbm == day.cells[8].median_dbm == ordered[(len(ordered) - 1) // 2]
    assert day.weakest_dbm == ordered[0]


def test_a_reading_out_of_range_counts_at_the_nearer_end() -> None:
    day = folded([reading(at("08:00"), signal_dbm=-4000), reading(at("09:00"), signal_dbm=12)]).last_day
    assert (day.weakest_dbm, day.cells[8].median_dbm, day.cells[9].median_dbm) == (-110, -110, 0)


def test_an_hour_without_a_reading_has_no_median() -> None:
    day = folded([lost(at("08:00"))]).last_day
    assert (day.median_dbm, day.weakest_dbm, day.cells[8].median_dbm, day.cells[8].link) == (None, None, None, None)


# --- days ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "expected", "hours"),
    [
        (DAY, 1440, list(range(24))),
        (SPRING, 1380, [0, 1, *range(3, 24)]),
        (AUTUMN, 1500, [0, 1, 2, 2, *range(3, 24)]),
    ],
    ids=["plain", "clock-forward", "clock-back"],
)
def test_a_day_is_as_long_as_it_really_was(day: date, expected: int, hours: list[int]) -> None:
    row = folded([reading(at("23:59", day))], last=day).last_day
    assert (row.expected, [cell.hour for cell in row.cells]) == (expected, hours)
    assert row.cells[-1].state == HourState.OK


def test_the_two_runs_of_an_hour_the_clock_ran_through_twice_share_one_column() -> None:
    first = at("02:30", AUTUMN)
    seen = [reading(first, signal_dbm=-60), lost(first + 60), reading(first + 3600, signal_dbm=-72, link=ATTIC_5)]
    columns = by_clock_hour(folded(seen, last=AUTUMN).last_day.cells)
    twice = columns[2]
    assert twice is not None
    assert (len(columns), twice.state, twice.median_dbm, twice.link) == (24, HourState.LOST, -72, HALL_5)


def test_an_hour_the_clock_skipped_has_an_empty_column() -> None:
    columns = by_clock_hour(folded([reading(at("12:00", SPRING))], last=SPRING).last_day.cells)
    assert [hour for hour, cell in enumerate(columns) if cell is None] == [2]


def test_every_day_of_the_window_gets_a_row_and_midnight_starts_the_next() -> None:
    seen = [reading(at("23:59", DAY_BEFORE)), reading(at("00:00"))]
    days = folded(seen, days=3).days
    assert [(row.window.day.day, row.samples) for row in days] == [(2, 0), (3, 1), (4, 1)]


def test_the_time_before_the_first_sample_counts_at_the_interval_that_sample_came_at() -> None:
    day = folded([reading(at("12:00") + 300 * step) for step in range(144)], interval_s=60).last_day
    assert (day.samples, day.expected, day.intervals_s) == (144, 288, (300,))


def test_samples_outside_the_window_are_not_counted() -> None:
    after = at("23:59") + 60
    assert folded([reading(at("00:00") - 60), reading(at("00:00")), reading(after)]).last_day.samples == 1
    assert fold_speaker(SPEAKER, [reading(at("00:00") - 60), reading(after)], rules=rules()) is None


def test_a_speaker_shows_its_latest_name_and_address() -> None:
    seen = [reading(at("08:00")), reading(at("09:00"), name=f"Speaker B{chr(27)}", ip="192.0.2.22")]
    report = folded(seen)
    assert (report.name, report.address) == ("Speaker B", "192.0.2.22")


def test_a_speaker_without_a_printable_name_shows_its_id() -> None:
    assert folded([reading(at("08:00"), name=chr(27))]).name == SPEAKER


# --- spans and spells ---------------------------------------------------------------------------


def test_hits_five_minutes_apart_are_one_dropout_and_six_minutes_apart_are_two() -> None:
    seen = [lost(at("08:00")), lost(at("08:05")), lost(at("08:11"))]
    day = folded(seen).last_day
    assert [(span.start, span.end, span.minutes, span.lost) for span in day.lost_spans] == [
        ("08:00", "08:05", 6, 2),
        ("08:11", "08:11", 1, 1),
    ]
    assert (day.lost, day.lost_span_count) == (3, 2)


def test_a_spell_joins_dropouts_and_silence_up_to_ten_minutes_apart() -> None:
    seen = [lost(at("08:00")), silent(at("08:10")), lost(at("08:21"))]
    day = folded(seen).last_day
    assert [(spell.start, spell.end, spell.lost, spell.silent) for spell in day.spells] == [
        ("08:00", "08:10", 1, 1),
        ("08:21", "08:21", 1, 0),
    ]
    assert [(span.start, span.silent) for span in day.silent_spans] == [("08:10", 1)]
    assert day.spell_count == 2


def test_hits_in_consecutive_samples_join_whatever_the_interval() -> None:
    seen = [lost(at("08:00")), lost(at("09:00")), lost(at("11:00"))]
    day = folded(seen, interval_s=3600).last_day
    assert [(span.start, span.end, span.minutes) for span in day.lost_spans] == [
        ("08:00", "09:00", 120),
        ("11:00", "11:00", 60),
    ]


def test_the_first_eight_events_of_a_day_are_kept_and_the_rest_counted() -> None:
    seen: list[Reading] = []
    for hour in range(10):
        link = HALL_2 if hour % 2 else HALL_5
        seen += [
            lost(at(f"{hour:02d}:00")),
            silent(at(f"{hour:02d}:20")),
            reading(at(f"{hour:02d}:41"), link=link),
        ]
    day = folded(seen).last_day
    kept = (day.lost_spans, day.silent_spans, day.spells, day.changes)
    assert [len(events) for events in kept] == [8, 8, 8, 8]
    assert (day.lost_span_count, day.silent_span_count, day.spell_count) == (10, 10, 20)
    assert day.lost_spans[-1].start == "07:00"


# --- the radio ----------------------------------------------------------------------------------


def test_a_change_of_channel_or_access_point_is_seen_across_a_dropout_and_midnight() -> None:
    seen = [
        reading(at("23:58", DAY_BEFORE), link=HALL_5),
        lost(at("23:59", DAY_BEFORE)),
        reading(at("00:00"), link=ATTIC_5),
        reading(at("00:01"), link=HALL_2),
        reading(at("00:02"), link=HALL_2),
    ]
    before, day = folded(seen, days=2).days
    assert (before.change_count, before.last_change_at) == (0, "")
    assert [(change.at, change.before, change.after) for change in day.changes] == [
        ("00:00", HALL_5, ATTIC_5),
        ("00:01", ATTIC_5, HALL_2),
    ]
    assert (day.change_count, day.last_change_at) == (2, "00:01")
    assert day.links == (LinkShare(link=HALL_2, samples=2), LinkShare(link=ATTIC_5, samples=1))


def test_the_sample_before_the_window_tells_the_first_change() -> None:
    day = folded([reading(at("00:00") - 60, link=HALL_2), reading(at("00:00"), link=HALL_5)]).last_day
    assert [(change.at, change.before) for change in day.changes] == [("00:00", HALL_2)]
    assert day.cells[0].state == HourState.CHANGED


def test_failed_transmits_add_up_across_resets_from_the_sample_before_the_window() -> None:
    counts = [100, 130, None, 140, 5, 7]
    seen = [reading(at("00:00") + 60 * (i - 1), tx_failed=count) for i, count in enumerate(counts)]
    day = folded(seen).last_day
    assert (day.tx_failed, day.resets) == (30 + 10 + 5 + 2, 1)


def test_the_first_counter_ever_seen_adds_nothing() -> None:
    assert folded([reading(at("08:00"), tx_failed=5000)]).last_day.tx_failed == 0


def test_radios_past_the_twelfth_count_as_others() -> None:
    links = [Link(f"00:00:5e:00:53:{i:02x}", 5300) for i in range(15)]
    seen = [reading(at("08:00") + 60 * i, link=link) for i, link in enumerate(links)]
    day = folded(seen).last_day
    assert len(day.links) == 13
    assert day.links[0] == LinkShare(link=OTHER_LINKS, samples=3)
    assert day.change_count == 12


# --- the lanes ----------------------------------------------------------------------------------


def test_the_runs_cover_the_window_and_hold_a_radio_through_a_short_gap() -> None:
    seen = [
        reading(at("06:00"), link=HALL_5),
        reading(at("06:11"), link=HALL_5),
        reading(at("06:22"), link=HALL_2),
        reading(at("06:34"), link=HALL_2),
    ]
    runs = folded(seen).runs
    assert runs == (
        LinkRun(None, 6 * 3600),
        LinkRun(HALL_5, 22 * 60),
        LinkRun(HALL_2, 60),
        LinkRun(None, 11 * 60),
        LinkRun(HALL_2, 60),
        LinkRun(None, 24 * 3600 - 6 * 3600 - 35 * 60),
    )


def test_a_speaker_without_wifi_is_on_no_channel_from_the_first_such_sample_on() -> None:
    seen = [reading(at("00:00")), *(lost(at("00:01") + 60 * i) for i in range(1439))]
    speaker = folded(seen)
    assert speaker.runs == (LinkRun(HALL_5, 60), LinkRun(None, 24 * 3600 - 60))
    assert speaker.radio_time == (LinkRun(HALL_5, 60),)


def test_after_a_dropout_no_channel_is_known_until_a_sample_names_one() -> None:
    seen = [
        *(reading(at("00:00") + 60 * i) for i in range(60)),
        lost(at("01:00")),
        reading(at("01:01"), link=None, signal_dbm=None),
        *(reading(at("01:02") + 60 * i) for i in range(1378)),
    ]
    assert folded(seen).runs == (LinkRun(HALL_5, 3600), LinkRun(None, 120), LinkRun(HALL_5, 1378 * 60))


def _no_login(ts: int) -> Reading:
    return reading(ts, outcome=SshOutcome.REFUSED, link=None, signal_dbm=None)


def _unanswered(ts: int) -> Reading:
    return reading(ts, reachable=False, link=None, signal_dbm=None)


@pytest.mark.parametrize("untold", [None, _no_login, _unanswered], ids=["missing", "no-login", "no-answer"])
@pytest.mark.parametrize(("minutes", "held"), [(1, True), (10, True), (11, False), (300, False)])
def test_every_kind_of_sample_that_tells_no_radio_keeps_the_one_before_for_ten_minutes(
    untold: Callable[[int], Reading] | None, minutes: int, *, held: bool
) -> None:
    gap = range(600, 600 + minutes)
    seen = [
        *(reading(at("00:00") + 60 * i) for i in range(600)),
        *(untold(at("00:00") + 60 * i) for i in gap if untold is not None),
        *(reading(at("00:00") + 60 * i) for i in range(gap.stop, 1440)),
    ]
    whole = (LinkRun(HALL_5, 24 * 3600),)
    cut = (LinkRun(HALL_5, 36_000), LinkRun(None, minutes * 60), LinkRun(HALL_5, (840 - minutes) * 60))
    assert folded(seen).runs == (whole if held else cut)


def test_a_sample_on_no_network_ends_the_radio_at_once() -> None:
    seen = [
        off_wifi(at("10:00")) if ts == at("10:00") else reading(ts) for ts in range(at("00:00"), at("23:59") + 60, 60)
    ]
    assert folded(seen).runs == (LinkRun(HALL_5, 36_000), LinkRun(None, 60), LinkRun(HALL_5, 50_340))


def test_a_signal_beside_no_network_is_no_reading_of_the_day() -> None:
    left_over = reading(at("08:00"), connected=False, signal_dbm=-90, reachable=False)
    day = folded([left_over, reading(at("08:01"), signal_dbm=-70)]).last_day
    assert left_over.state is HourState.OFF_WIFI
    assert (day.off_wifi, day.silent, day.median_dbm) == (1, 0, -70)


def test_an_hour_shows_the_worst_of_silence_no_network_and_a_change() -> None:
    changed = [reading(at("08:00")), reading(at("08:01"), link=HALL_2)]
    assert _cell([*changed, off_wifi(at("08:02"))]) is HourState.OFF_WIFI
    assert _cell([*changed, off_wifi(at("08:02")), silent(at("08:03"))]) is HourState.SILENT


def _cell(seen: list[Reading]) -> HourState:
    return folded(seen).last_day.cells[8].state


def test_a_speaker_little_is_known_of_ranks_below_trouble_and_above_the_healthy() -> None:
    minutes = [at("00:00") + 60 * minute for minute in range(1440)]
    names = {
        "a-healthy": [reading(ts) for ts in minutes],
        "z-few-samples": [reading(at("08:00"), signal_dbm=-40), reading(at("09:07"), signal_dbm=-40)],
        "y-no-login": [reading(ts, signal_dbm=-40) if ts < at("00:05") else refused(ts) for ts in minutes],
        "x-off-wifi": [off_wifi(ts) if ts < at("01:00") else reading(ts, signal_dbm=-40) for ts in minutes],
        "silent": [silent(ts) for ts in minutes],
        "lost": [lost(ts) for ts in minutes],
    }
    reports = [fold_speaker(name, seen, rules=rules()) for name, seen in names.items()]
    order = [report.device_id for report in ranked([report for report in reports if report is not None])]
    assert order == ["lost", "silent", "z-few-samples", "y-no-login", "x-off-wifi", "a-healthy"]


def test_a_speaker_partly_unknown_ranks_below_one_on_no_network_and_above_one_without_a_signal() -> None:
    minutes = [at("00:00") + 60 * minute for minute in range(1440)]
    names = {
        "a-no-signal": [reading(ts, signal_dbm=None) for ts in minutes],
        "b-unknown-119": [refused(ts) if ts < at("01:59") else reading(ts, signal_dbm=-40) for ts in minutes],
        "x-unknown-120": [refused(ts) if ts < at("02:00") else reading(ts, signal_dbm=-40) for ts in minutes],
        "y-unknown-180": [refused(ts) if ts < at("03:00") else reading(ts, signal_dbm=-40) for ts in minutes],
        "z-off-wifi": [off_wifi(ts) if ts < at("00:15") else reading(ts, signal_dbm=-40) for ts in minutes],
    }
    order = [speaker.device_id for speaker in ranked([_fold(name, seen) for name, seen in names.items()])]
    assert order == ["z-off-wifi", "y-unknown-180", "x-unknown-120", "a-no-signal", "b-unknown-119"]


def _fold(name: str, seen: list[Reading]) -> SpeakerReport:
    report = fold_speaker(name, seen, rules=rules())
    assert report is not None
    return report


@pytest.mark.parametrize(
    ("limit", "unknown", "trouble"), [(720, 719, False), (720, 721, True), (30, 29, False), (30, 30, True)]
)
def test_the_limit_of_unknown_minutes_decides_and_most_of_a_day_is_always_too_much(
    limit: int, unknown: int, *, trouble: bool
) -> None:
    seen = [refused(at("00:00") + 60 * i) if i < unknown else reading(at("00:00") + 60 * i) for i in range(1440)]
    assert folded(seen, unknown_minutes=limit).last_day.trouble is (HourState.NO_LOGIN if trouble else None)


@pytest.mark.parametrize(("refusals", "too_much"), [(159, True), (158, False)])
def test_the_limit_judges_the_whole_minutes_the_report_shows(refusals: int, *, too_much: bool) -> None:
    # 45 s apart: 159 of them are 119.25 minutes, shown as 120.
    seen = [refused(at("00:00") + 45 * i) if i < refusals else reading(at("00:00") + 45 * i) for i in range(1920)]
    assert folded(seen, interval_s=45).last_day.too_unknown is too_much


def test_most_of_a_short_day_is_too_much_below_the_longest_limit() -> None:
    # 23 hours: more than half of it is less than the longest limit the settings allow.
    spring = date(2026, 3, 29)
    start = at("00:00", spring)
    seen = [refused(start + 60 * i) if i < 691 else reading(start + 60 * i) for i in range(1380)]
    day = folded(seen, last=spring, unknown_minutes=720).last_day
    assert (day.too_unknown, day.trouble) == (True, HourState.NO_LOGIN)


def test_one_sample_that_tells_no_radio_cuts_no_lane_whatever_the_interval() -> None:
    seen = [_no_login(at("00:00") + 1800 * i) if i == 20 else reading(at("00:00") + 1800 * i) for i in range(48)]
    assert folded(seen, interval_s=1800).runs == (LinkRun(HALL_5, 24 * 3600),)


def test_a_radio_change_during_the_outage_counts_nothing_for_the_radio_before() -> None:
    seen = [reading(at("00:00")), *(lost(at("00:01") + 60 * i) for i in range(59)), reading(at("01:00"), link=HALL_2)]
    speaker = folded(seen)
    assert speaker.last_day.change_count == 1
    assert speaker.radio_time == (LinkRun(HALL_5, 60), LinkRun(HALL_2, 60))


@pytest.mark.parametrize("untold", [lost, _no_login], ids=["no-wifi", "no-login"])
def test_lanes_drawn_by_the_hour_leave_the_hours_without_a_known_radio_blank(
    untold: Callable[[int], Reading],
) -> None:
    # Six hours of hopping, then six hours that tell no radio but for one minute in each.
    hop = [reading(at("00:00") + 60 * i, link=HALL_2 if i // 3 % 2 else HALL_5) for i in range(360)]
    gone = [reading(ts) if i % 60 == 30 else untold(ts) for i in range(360) for ts in [at("06:00") + 60 * i]]
    speaker = folded([*hop, *gone, *(reading(at("12:00") + 60 * i) for i in range(720))])
    assert speaker.runs[-2:] == (LinkRun(None, 6 * 3600), LinkRun(HALL_5, 12 * 3600))
    assert (len(speaker.hourly), speaker.hourly[6:12]) == (24, (None,) * 6)
    # Half the hours of a step are enough to name it, fewer leave it blank.
    assert coarser_runs(speaker, limit=2)[0].link == HALL_5
    assert sum(run.seconds for run in coarser_runs(speaker, limit=2)) == 24 * 3600


@pytest.mark.parametrize("last", [date(2026, 3, 29), date(2026, 10, 25)], ids=["23-hours", "25-hours"])
def test_every_hourly_cell_has_its_radio_on_the_days_the_clock_changes(last: date) -> None:
    speaker = folded([reading(at("12:00", last))], last=last, days=2)
    assert len(speaker.hourly) == sum(len(day.cells) for day in speaker.days)


def _hopping(hops: int, *, every_s: int) -> Iterator[Reading]:
    for hop in range(hops):
        yield reading(at("00:00") + hop * every_s, link=HALL_2 if hop % 2 else HALL_5)


def test_as_many_runs_as_the_cap_are_kept_and_one_more_is_drawn_hour_by_hour() -> None:
    # The rest of the day after the last sample is one run more.
    kept = folded(_hopping(RUNS_KEPT - 1, every_s=600))
    coarse = folded(_hopping(RUNS_KEPT, every_s=600))
    assert (len(kept.runs), kept.runs[0]) == (RUNS_KEPT, LinkRun(HALL_5, 600))
    assert all(run.seconds % 3600 == 0 for run in coarse.runs)
    assert sum(run.seconds for run in kept.runs) == sum(run.seconds for run in coarse.runs) == 24 * 3600


def test_the_time_on_each_radio_is_exact_however_coarse_the_runs_are() -> None:
    seen = [*_hopping(RUNS_KEPT + 1, every_s=600), reading(at("07:55"), link=ATTIC_5)]
    coarse = folded(sorted(seen, key=lambda reading: reading.ts))
    assert ATTIC_5 not in {run.link for run in coarse.runs}
    assert coarse.radio_time == (
        # The last sample stands for as long as the closest two before it were apart.
        LinkRun(HALL_5, 24 * 600 + 300),
        LinkRun(HALL_2, 24 * 600 - 300),
        LinkRun(ATTIC_5, 300),
    )


def test_the_time_on_a_radio_counts_from_the_window_on_and_the_others_as_one() -> None:
    links = [Link(f"00:00:5e:00:53:{i:02x}", 5300) for i in range(40)]
    seen = [reading(at("00:00") + 60 * (i - 1), link=link) for i, link in enumerate(links)]
    told = folded(seen).radio_time
    assert links[0] not in {run.link for run in told}
    assert len(told) == 12
    assert told[-1] == LinkRun(OTHER_LINKS, (40 - 12) * 60)


def test_lanes_get_coarser_only_as_far_as_the_limit_asks() -> None:
    # Forty minutes of each hour on its own radio, the rest on the other one: 25 runs, 24 when drawn
    # by the hour, and one by two hours, where the two tie and the radio used first is shown.
    tens = [(hour, ten) for hour in range(24) for ten in range(6)]
    report = folded(
        reading(at(f"{hour:02d}:{ten}0"), link=HALL_2 if (hour + ten // 4) % 2 else HALL_5) for hour, ten in tens
    )
    assert len(report.runs) > 24
    assert coarser_runs(report, limit=len(report.runs)) == report.runs
    assert [run.seconds for run in coarser_runs(report, limit=24)] == [3600] * 24
    assert coarser_runs(report, limit=23) == (LinkRun(HALL_5, 24 * 3600),)


# --- order, levels, memory ----------------------------------------------------------------------


def test_the_speaker_that_needs_attention_comes_first() -> None:
    names = {
        "ok": [reading(at("08:00"), name="ok"), silent(at("08:01"))],
        "no-login": [reading(at("08:00"), outcome=SshOutcome.REFUSED, link=None, signal_dbm=None)],
        "silent-15": [silent(at(f"08:{minute:02d}")) for minute in range(15)],
        "silent-20": [silent(at(f"08:{minute:02d}")) for minute in range(20)],
        "weak": [reading(at("08:00"), name="weak", signal_dbm=-80)],
        "gone": [reading(at("08:00", DAY_BEFORE), name="gone")],
        "lost-1": [lost(at("08:00"))],
        "lost-2": [lost(at("08:00")), lost(at("08:01"))],
    }
    reports = [fold_speaker(name, seen, rules=rules(days=2)) for name, seen in names.items()]
    order = ranked([report for report in reports if report is not None])
    assert [report.device_id for report in order] == [
        "lost-2", "lost-1", "silent-20", "silent-15", "gone", "no-login", "weak", "ok",
    ]  # fmt: skip


def test_speakers_in_the_same_state_stand_in_the_order_of_their_ids() -> None:
    alike = [fold_speaker(each, [reading(at("08:00"))], rules=rules()) for each in ("b", "c", "a")]
    assert [speaker.device_id for speaker in ranked([each for each in alike if each is not None])] == ["a", "b", "c"]


def test_a_few_silent_minutes_do_not_move_a_speaker_up() -> None:
    few = fold_speaker("few", [silent(at(f"08:{minute:02d}")) for minute in range(14)], rules=rules())
    weaker = fold_speaker("weaker", [reading(at("08:00"), signal_dbm=-61)], rules=rules())
    assert few is not None
    assert weaker is not None
    assert [speaker.device_id for speaker in ranked([few, weaker])] == ["weaker", "few"]


@pytest.mark.parametrize(
    ("dbm", "level"),
    [
        (-65, SignalLevel.GOOD),
        (-66, SignalLevel.FAIR),
        (-70, SignalLevel.FAIR),
        (-71, SignalLevel.WEAK),
        (-76, SignalLevel.WEAK),
        (-77, SignalLevel.VERY_WEAK),
    ],
)
def test_a_level_holds_down_to_its_limit(dbm: int, level: SignalLevel) -> None:
    assert SignalLimits().level(dbm) == level


def _worst(samples: int) -> Iterator[Reading]:
    # Every sample changes the radio and every third one is a dropout, over one day.
    for i in range(samples):
        ts = at("00:00") + i * 86_400 // samples
        yield lost(ts) if i % 3 == 0 else reading(ts, link=Link(f"00:00:5e:00:53:{i % 40:02x}", 5300))


def _peak(samples: int) -> int:
    folded(_worst(samples))
    tracemalloc.start()
    folded(_worst(samples))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return peak


def test_memory_does_not_grow_with_the_samples() -> None:
    assert _peak(40_000) < _peak(2_000) + 20_000
