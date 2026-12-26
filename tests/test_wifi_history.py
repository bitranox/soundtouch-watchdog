"""The fold from stored samples to the Wi-Fi history a page draws."""

from __future__ import annotations

import tracemalloc
from typing import TYPE_CHECKING

import pytest
from wifi_samples import ATTIC_5, HALL_2, HALL_5, check_failed, lost, off_wifi, reading, refused, silent

from soundtouch_watchdog.domain.wifi_history import (
    CHANGES_KEPT,
    MOST_BUCKETS,
    STRETCHES_KEPT,
    HistoryRange,
    RadioChange,
    Stretch,
    WifiHistory,
    fold_history,
    history_window,
)
from soundtouch_watchdog.domain.wifi_report import HourState, Reading

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

NOW = 1_796_400_000 + 17  # a few seconds past a minute, as a request comes
DAY = history_window(HistoryRange.DAY, now=NOW)


def good(since: int, until: int, *, every_s: int = 60) -> Iterator[Reading]:
    """A good reading in every round of a stretch."""
    return (reading(ts) for ts in range(since, until, every_s))


def with_changed(changed: Iterable[Reading], *, since: int = DAY.start, until: int = NOW) -> list[Reading]:
    """Good readings each minute, with ``changed`` in place of those at the same minute."""
    return sorted({**{r.ts: r for r in good(since, until)}, **{r.ts: r for r in changed}}.values(), key=lambda r: r.ts)


def day(readings: Iterable[Reading], *, usual_s: int = 60) -> WifiHistory:
    """The history of the last 24 hours."""
    return fold_history(readings, window=DAY, usual_s=usual_s)


# --- the window ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("asked", "seconds"),
    [(HistoryRange.DAY, 86_400), (HistoryRange.WEEK, 7 * 86_400), (HistoryRange.MONTH, 30 * 86_400)],
)
def test_a_window_reaches_back_its_whole_range_in_at_most_300_buckets(asked: HistoryRange, seconds: int) -> None:
    window = history_window(asked, now=NOW)
    assert window.end == NOW
    assert 0 <= (NOW - seconds) - window.start < window.width_s
    assert window.start % window.width_s == 0
    assert (window.count - 1) * window.width_s < window.end - window.start <= window.count * window.width_s
    assert 0 < window.count <= MOST_BUCKETS


def test_a_window_on_the_grid_has_no_empty_last_bucket() -> None:
    now = 10_800 * 166_000
    window = history_window(HistoryRange.MONTH, now=now)
    assert window.start + window.count * window.width_s == now


# --- buckets ------------------------------------------------------------------------------------


def test_a_bucket_keeps_the_weakest_the_middle_and_the_strongest_signal_and_counts_its_samples() -> None:
    first = DAY.start
    history = day(with_changed([reading(first, signal_dbm=-80), reading(first + 60, signal_dbm=-41)]))
    bucket = history.buckets[0]
    assert (bucket.start, bucket.samples) == (first, 5)
    assert (bucket.weakest_dbm, bucket.median_dbm, bucket.strongest_dbm) == (-80, -60, -41)


def test_every_bucket_is_there_and_one_without_a_reading_says_so_with_none_not_zero() -> None:
    history = day(good(DAY.start, DAY.start + 300))
    assert len(history.buckets) == DAY.count
    assert [b.start for b in history.buckets] == [DAY.start + i * DAY.width_s for i in range(DAY.count)]
    empty = history.buckets[1]
    assert (empty.samples, empty.weakest_dbm, empty.median_dbm, empty.strongest_dbm) == (0, None, None, None)
    assert empty.seconds == {HourState.NO_SAMPLES: 300}


def test_the_newest_bucket_tells_its_signal_and_samples_from_after_the_window_do_not_count() -> None:
    history = day(good(DAY.start, NOW + 600))
    newest = history.buckets[-1]
    assert (newest.samples, newest.weakest_dbm, newest.median_dbm, newest.strongest_dbm) == (1, -60, -60, -60)
    assert history.last_sample == NOW - 17


def test_a_signal_beside_no_network_is_no_reading() -> None:
    history = day(with_changed([reading(DAY.start, connected=False, link=None, signal_dbm=-90)]))
    assert history.buckets[0].weakest_dbm == -60


def test_time_is_shared_out_over_the_buckets_it_lies_in() -> None:
    hour = -(-DAY.start // 3600) * 3600
    history = fold_history(good(hour, NOW, every_s=3600), window=DAY, usual_s=3600)
    inside = history.buckets[(hour - DAY.start) // DAY.width_s :]
    assert all(bucket.seconds.get(HourState.NO_SAMPLES, 0) == 0 for bucket in inside)
    assert sum(bucket.samples for bucket in inside) == len(range(hour, NOW, 3600))


@pytest.mark.parametrize("make", [lost, silent, off_wifi, refused, check_failed])
def test_one_bad_minute_in_a_month_is_seen_in_its_bucket(make: Callable[[int], Reading]) -> None:
    window = history_window(HistoryRange.MONTH, now=NOW)
    ts = window.start + 11 * window.width_s + 120
    readings = with_changed([make(ts)], since=window.start)
    history = fold_history(readings, window=window, usual_s=60)
    assert history.buckets[11].seconds[make(ts).state] == 60
    assert history.stretches == (Stretch(make(ts).state, ts, ts + 60),)


def test_the_time_of_all_buckets_is_the_time_covered() -> None:
    bad = [lost(DAY.start + 600), refused(DAY.start + 900), silent(DAY.start + 1200)]
    readings = [r for r in with_changed(bad) if not 5000 < r.ts - DAY.start < 9000]
    history = day(readings)
    assert sum(sum(bucket.seconds.values()) for bucket in history.buckets) == NOW - DAY.start


# --- stretches ----------------------------------------------------------------------------------


def test_bad_minutes_in_a_row_are_one_stretch_and_a_good_one_between_makes_two() -> None:
    at = DAY.start + 6000
    history = day(with_changed([lost(at), lost(at + 60), lost(at + 180)]))
    assert history.stretches == (
        Stretch(HourState.LOST, at, at + 120),
        Stretch(HourState.LOST, at + 180, at + 240),
    )
    assert history.stretch_count == 2


def test_missing_samples_are_a_stretch_of_their_own_and_part_no_dropout_in_silence() -> None:
    at = DAY.start + 6000
    readings = [r for r in with_changed([lost(at), lost(at + 600)]) if not at < r.ts < at + 600]
    assert [(s.state, s.start, s.end) for s in day(readings).stretches] == [
        (HourState.LOST, at, at + 60),
        (HourState.NO_SAMPLES, at + 60, at + 600),
        (HourState.LOST, at + 600, at + 660),
    ]


def test_time_before_the_first_sample_is_missing_and_told() -> None:
    history = day(good(DAY.start + 3600, NOW))
    assert history.stretches == (Stretch(HourState.NO_SAMPLES, DAY.start, DAY.start + 3600),)
    assert history.first_sample == DAY.start + 3600


def test_a_round_still_on_its_way_is_not_missing_and_one_a_whole_interval_late_is() -> None:
    last = NOW - 17 - 60
    assert day(good(DAY.start, last + 1)).stretches == ()
    assert day(good(DAY.start, last - 59)).stretches == (Stretch(HourState.NO_SAMPLES, last, NOW),)


def test_a_dropout_that_began_before_the_window_starts_with_it() -> None:
    before = DAY.start - 3600
    window = DAY
    readings = [lost(before) if r.ts == before else r for r in good(before, NOW, every_s=3600)]
    assert fold_history(readings, window=window, usual_s=3600).stretches == ()
    readings = [lost(r.ts) if r.ts < DAY.start else r for r in good(DAY.start - 90, NOW, every_s=60)]
    readings = [r for r in readings if r.ts != DAY.start]
    history = fold_history(readings, window=window, usual_s=60)
    assert history.stretches[0].start == DAY.start
    assert history.stretches[0].state is HourState.LOST


def test_the_newest_stretches_are_kept_and_all_are_counted() -> None:
    history = day(with_changed(lost(ts) for ts in range(DAY.start, NOW, 120)))
    assert len(history.stretches) == STRETCHES_KEPT
    assert history.stretch_count == len(range(DAY.start, NOW, 120))
    assert history.stretches[-1].start > NOW - 200


def test_without_a_sample_the_whole_range_is_missing() -> None:
    history = day([])
    assert (history.first_sample, history.last_sample, history.link) == (None, None, None)
    assert history.stretches == (Stretch(HourState.NO_SAMPLES, DAY.start, NOW),)


# --- the radio ----------------------------------------------------------------------------------


def test_a_change_of_radio_is_told_with_both_sides_and_across_a_dropout() -> None:
    at = DAY.start + 6000
    readings = [
        r if r.ts < at else lost(r.ts) if r.ts == at else reading(r.ts, link=HALL_2) for r in good(DAY.start, NOW)
    ]
    history = day(readings)
    assert [(c.ts, c.before, c.after) for c in history.changes] == [(at + 60, HALL_5, HALL_2)]
    assert (history.first_link, history.link, history.change_count) == (HALL_5, HALL_2, 1)


def test_the_sample_before_the_window_tells_the_first_change() -> None:
    before = [reading(DAY.start - 60, link=ATTIC_5)]
    history = day([*before, *good(DAY.start, NOW)])
    assert [(c.ts, c.before) for c in history.changes] == [(DAY.start, ATTIC_5)]
    assert history.first_link == ATTIC_5
    assert history.first_sample == DAY.start


def test_the_newest_changes_are_kept_and_all_are_counted() -> None:
    readings = [reading(r.ts, link=HALL_2 if r.ts % 120 else HALL_5) for r in good(DAY.start, NOW)]
    history = day(readings)
    assert (len(history.changes), history.change_count) == (CHANGES_KEPT, len(readings) - 1)
    assert isinstance(history.changes[-1], RadioChange)
    assert history.changes[-1].ts == readings[-1].ts


def test_a_radio_named_beside_no_network_is_the_one_it_just_lost_and_no_change() -> None:
    history = day(with_changed([reading(DAY.start + 600, connected=False, link=HALL_2)]))
    assert (history.changes, history.link) == ((), HALL_5)


def test_a_change_before_the_window_is_not_listed_and_the_radio_after_it_came_first() -> None:
    before = [reading(DAY.start - 120, link=ATTIC_5), reading(DAY.start - 60, link=HALL_5)]
    history = day([*before, *good(DAY.start, NOW)])
    assert (history.changes, history.change_count, history.first_link) == ((), 0, HALL_5)


# --- memory -------------------------------------------------------------------------------------


def _peak(asked: HistoryRange) -> int:
    window = history_window(asked, now=NOW)

    def flapping() -> Iterator[Reading]:
        for ts in range(window.start, NOW, 60):
            yield lost(ts) if ts % 180 == 0 else reading(ts, link=HALL_2 if ts % 240 else ATTIC_5)

    fold_history(flapping(), window=window, usual_s=60)
    tracemalloc.start()
    try:
        fold_history(flapping(), window=window, usual_s=60)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_a_month_takes_no_more_memory_than_a_day() -> None:
    assert _peak(HistoryRange.MONTH) < 1.5 * _peak(HistoryRange.DAY)
