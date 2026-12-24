"""The days ``wifi report --since`` covers, and how a cut first day reads in the text."""

from __future__ import annotations

from datetime import UTC, date

import pytest
from wifi_samples import DAY, SPEAKER, VIENNA, at, lost, reading

from soundtouch_watchdog.domain.wifi_fold import FoldRules, fold_speaker
from soundtouch_watchdog.domain.wifi_report import DayWindow, SignalLimits, WifiReport, day_windows
from soundtouch_watchdog.domain.wifi_report_text import wifi_report_lines
from soundtouch_watchdog.domain.wifi_report_window import SinceRefusedError, windows_since, yesterday

pytestmark = pytest.mark.os_agnostic

NOW = at("09:00", date(2026, 12, 5))


def test_a_date_starts_at_its_midnight_and_ends_at_today_s() -> None:
    assert windows_since("2026-12-03", now=NOW, tz=VIENNA) == day_windows(DAY, days=2, tz=VIENNA)


@pytest.mark.parametrize("text", ["2026-12-03T14:59", "2026-12-03 14:00", "2026-12-03T13:30+00:00"])
def test_a_time_cuts_the_first_day_at_its_full_hour(text: str) -> None:
    first, second = windows_since(text, now=NOW, tz=VIENNA)
    whole, yesterdays = day_windows(DAY, days=2, tz=VIENNA)
    assert first == DayWindow(day=whole.day, start=at("14:00", whole.day), end=whole.end)
    assert second == yesterdays


def test_a_time_after_the_clock_was_set_back_is_cut_at_the_hour_it_falls_in() -> None:
    # 25 October 2026, a day of 25 hours: 14:00 is its sixteenth hour.
    first, *_ = windows_since("2026-10-25T14:20", now=NOW, tz=VIENNA)
    assert first.start == at("14:00", date(2026, 10, 25))
    assert first.hours == 10


@pytest.mark.parametrize("text", ["yesterday", "", "2026-13-01", "0001-01-01T00:00", "9999-12-31T23:59:59-12:00"])
def test_what_is_no_date_is_refused(text: str) -> None:
    with pytest.raises(SinceRefusedError, match=r"is no ISO date such as|days back|not before today"):
        windows_since(text, now=NOW, tz=VIENNA)


def test_today_is_refused_and_yesterday_is_the_shortest_window() -> None:
    with pytest.raises(SinceRefusedError, match="'2026-12-05' is not before today"):
        windows_since("2026-12-05", now=NOW, tz=VIENNA)
    assert len(windows_since("2026-12-04", now=NOW, tz=VIENNA)) == 1


def test_a_year_is_the_longest_window() -> None:
    assert len(windows_since("2025-12-05", now=NOW, tz=VIENNA)) == 365
    with pytest.raises(SinceRefusedError, match="more than 365 days back"):
        windows_since("2025-12-04", now=NOW, tz=VIENNA)


def test_yesterday_is_the_local_day() -> None:
    assert yesterday(at("00:30", date(2026, 12, 5)), tz=VIENNA) == DAY
    assert yesterday(at("00:30", date(2026, 12, 5)), tz=UTC) == date(2026, 12, 3)


def test_the_letters_of_a_cut_first_day_stay_under_their_hours() -> None:
    windows = windows_since("2026-12-03T22:00", now=NOW, tz=VIENNA)
    first = windows[0].day
    seen = [lost(at("22:00", first)), reading(at("23:00", first)), reading(at("00:00"))]
    speaker = fold_speaker(SPEAKER, seen, rules=FoldRules(windows=windows, interval_s=60, tz=VIENNA))
    assert speaker is not None
    lines = wifi_report_lines(
        WifiReport(site="home", interval_s=60, limits=SignalLimits(), windows=windows, speakers=(speaker,))
    )
    assert f"  2026-12-03  {' ' * 22}D.  lost 1  slow 0" in "\n".join(lines)
    assert f"  2026-12-04  .{'-' * 23}  lost 0  slow 0" in "\n".join(lines)
    assert not any("23 or 25 letters" in line for line in lines)
