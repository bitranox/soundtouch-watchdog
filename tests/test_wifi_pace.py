"""How long each stored sample stands for, whatever interval sampling ran at."""

from __future__ import annotations

from datetime import timedelta
from itertools import permutations
from typing import TYPE_CHECKING

import pytest
from wifi_samples import DAY, HALL_2, HALL_5, SPEAKER, at, folded, lost, reading, report_of, silent

from soundtouch_watchdog.domain.wifi_pace import LOOK_AHEAD_S, LOOK_BACK_S
from soundtouch_watchdog.domain.wifi_report import LinkRun, Reading
from soundtouch_watchdog.domain.wifi_report_message import with_wifi_report
from soundtouch_watchdog.domain.wifi_report_text import wifi_report_lines

if TYPE_CHECKING:
    from collections.abc import Iterable

DAY_BEFORE = DAY - timedelta(days=1)
MIDNIGHT = at("00:00")
WHOLE_DAY_S = 24 * 3600


def _every(seconds: int, start_s: int = 0, end_s: int = WHOLE_DAY_S) -> list[Reading]:
    """Good samples of the day, one every ``seconds`` from ``start_s`` to ``end_s`` after midnight."""
    return [reading(MIDNIGHT + second) for second in range(start_s, end_s, seconds)]


@pytest.mark.parametrize(
    ("seen", "setting_s", "expected"),
    [
        ([sample for index, sample in enumerate(_every(60)) if index % 10 != 5], 60, 1440),
        ([sample for index, sample in enumerate(_every(60)) if not 300 <= index < 320 or index % 2], 60, 1440),
        ([*_every(60, 0, 36_000), *_every(60, 39_600)], 60, 1440),
        ([*_every(300, 0, 36_000), *_every(300, 39_600)], 60, 288),
        (_every(300), 60, 288),
        (_every(60), 300, 1440),
        (_every(3600), 60, 24),
        ([*_every(60, 0, 43_200), *_every(300, 43_200)], 300, 720 + 144),
        ([*_every(300, 0, 43_200), *_every(60, 43_200)], 60, 144 + 720),
        (_every(60, 43_200, 43_201), 60, 1440),
    ],
    ids=[
        "single-ones-missing", "every-second-missing-for-a-while", "an-hour-missing", "an-hour-missing-at-300",
        "set-shorter-since", "set-longer-since", "hourly", "60-to-300-at-noon", "300-to-60-at-noon", "one-sample",
    ],
)  # fmt: skip
def test_a_day_expects_the_samples_of_the_interval_it_was_sampled_at(
    seen: list[Reading], setting_s: int, expected: int
) -> None:
    assert folded(seen, interval_s=setting_s).last_day.expected == expected


def _changed(old_s: int, new_s: int, *, at_s: int, first_s: int = -LOOK_BACK_S) -> list[Reading]:
    """Samples of a sampler that missed none, set from one interval to another ``at_s`` after midnight."""
    until_s = WHOLE_DAY_S + LOOK_AHEAD_S
    seconds = [*range(first_s, at_s, old_s), *range(-(-at_s // new_s) * new_s, until_s, new_s)]
    return [reading(MIDNIGHT + second) for second in seconds]


@pytest.mark.parametrize(
    "at_s",
    [-7200, 1500, 3000, 18_420, 43_200, 75_600, 82_800, 84_600, 86_280, 86_370],
    ids=["22:00-before", "00:25", "00:50", "05:07", "12:00", "21:00", "23:00", "23:30", "23:58", "23:59:30"],
)
@pytest.mark.parametrize(("old_s", "new_s"), [*permutations((30, 60, 300, 900, 3600), 2)])
def test_a_changed_interval_leaves_out_no_more_than_the_wait_for_its_first_sample(
    old_s: int, new_s: int, at_s: int
) -> None:
    last_old = (at_s - 1) // old_s * old_s
    first_new = -(-at_s // new_s) * new_s
    # A last sample that is on the new grid as well may as well be the first of the new ones.
    stands_s = new_s if new_s > old_s and last_old % new_s == 0 else old_s
    waited = range(max(last_old + stands_s, 0), min(first_new, WHOLE_DAY_S))
    seen = _changed(old_s, new_s, at_s=at_s)
    assert folded(seen, interval_s=new_s).last_day.time.missing == len(waited) < new_s


@pytest.mark.parametrize(("old_samples", "missing_s"), [(6, 0), (5, 5 * 240)], ids=["enough", "too-few"])
def test_the_first_samples_there_are_tell_their_interval_from_six_gaps_on(old_samples: int, missing_s: int) -> None:
    seen = [*_every(300, 0, old_samples * 300 - 299), *_every(60, old_samples * 300)]
    assert folded(seen, interval_s=60).last_day.time.missing == missing_s


def test_first_samples_off_the_grid_of_their_gaps_are_not_taken_for_a_longer_interval() -> None:
    seen = [*_every(120, 60, 1501), *_every(60, 1560)]
    assert folded(seen, interval_s=60).last_day.time.missing == 60 + 12 * 60


def test_a_sample_missing_right_after_a_change_to_a_shorter_interval_is_missing() -> None:
    seen = [each for each in _changed(300, 60, at_s=43_200) if each.ts not in {MIDNIGHT + 43_260, MIDNIGHT + 43_380}]
    assert folded(seen, interval_s=60).last_day.time.missing == 60


def test_a_sample_missing_after_the_first_one_there_is_counts_as_missing() -> None:
    seen = [each for each in _every(60) if each.ts != MIDNIGHT + 60]
    assert folded(seen, interval_s=300).last_day.time.missing == 60


def test_the_samples_around_the_days_are_in_none_of_their_figures() -> None:
    around = [lost(MIDNIGHT - 600), lost(MIDNIGHT - 60), *_every(60), lost(MIDNIGHT + WHOLE_DAY_S)]
    day = folded(around).last_day
    assert (day.samples, day.lost, day.time.lost) == (1440, 0, 0)


def _figures(seen: Iterable[Reading], *, setting_s: int) -> str:
    return with_wifi_report(None, report_of({SPEAKER: seen}, interval_s=setting_s)).subject.partition("Speaker A ")[2]


def test_a_lost_sample_counts_the_minutes_it_stood_for_when_it_was_taken() -> None:
    at_300 = [lost(sample.ts) if sample.ts == at("10:00") else sample for sample in _every(300)]
    at_60 = [lost(sample.ts) if sample.ts == at("10:00") else sample for sample in _every(60)]
    assert _figures(at_300, setting_s=60) == "lost 5 slow 0"
    assert _figures(at_60, setting_s=300) == "lost 1 slow 0"
    assert [span.minutes for span in folded(at_300, interval_s=60).last_day.lost_spans] == [5]


def test_minutes_of_a_day_the_setting_changed_add_up_from_both() -> None:
    day = [*_every(60, 0, 43_200), *_every(300, 43_200)]
    bad = {at("09:00"), at("15:00")}
    assert _figures([silent(each.ts) if each.ts in bad else each for each in day], setting_s=300) == "lost 0 slow 6"


def test_the_fifteen_minutes_are_minutes_whatever_the_setting_is_now() -> None:
    silence = [silent(each.ts) if at("10:00") <= each.ts < at("10:15") else each for each in _every(300)]
    day = folded(silence, interval_s=60).last_day
    assert (day.silent, day.silent_for_long) == (3, True)


def test_the_time_on_a_radio_ends_with_the_time_its_last_sample_stands_for() -> None:
    seen = [
        reading(sample.ts, link=HALL_2 if sample.ts >= at("12:00") else HALL_5) for sample in _every(1800, 0, 64_800)
    ]
    assert folded(seen, interval_s=60).radio_time == (LinkRun(HALL_5, 43_200), LinkRun(HALL_2, 21_600))


def test_the_legend_names_the_intervals_the_samples_were_taken_at() -> None:
    before = [reading(at("00:00", DAY_BEFORE) + second) for second in range(0, WHOLE_DAY_S, 300)]
    lines = wifi_report_lines(report_of({SPEAKER: [*before, *_every(60)]}, days=2))
    assert any(line.endswith("one every 60 or 300 seconds") for line in lines)


@pytest.mark.parametrize(
    ("start_s", "gaps_s"),
    [(0, (600, 600, 600, 300)), (-MIDNIGHT % 420, (420,)), (60, (120,))],
    ids=["few-as-short", "no-interval-the-settings-take", "off-its-grid"],
)
def test_far_apart_samples_that_sit_on_no_longer_grid_are_missing_ones(start_s: int, gaps_s: tuple[int, ...]) -> None:
    clock, seen = MIDNIGHT + start_s, list[Reading]()
    while clock < MIDNIGHT + WHOLE_DAY_S:
        seen.append(reading(clock))
        clock += gaps_s[len(seen) % len(gaps_s)]
    assert folded(seen, interval_s=60).last_day.expected == 1440


def test_a_sample_counts_no_longer_than_until_the_next_one() -> None:
    changed = 43_380
    day = [*_every(60, 0, changed + 1), *_every(48, changed + 12)]
    seen = [lost(sample.ts) if sample.ts == MIDNIGHT + changed else sample for sample in day]
    assert folded(seen, interval_s=48).last_day.time.lost == 12
