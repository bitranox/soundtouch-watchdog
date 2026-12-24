"""How long each stored sample stands for, whatever interval sampling ran at."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from wifi_samples import DAY, HALL_2, HALL_5, SPEAKER, at, folded, lost, reading, report_of, silent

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
