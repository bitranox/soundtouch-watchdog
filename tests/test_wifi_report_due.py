"""When a daily Wi-Fi report is owed, and the state's record of the last day settled."""

from __future__ import annotations

import dataclasses
import json
from datetime import date, datetime, time
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest

from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.state import StoredState
from soundtouch_watchdog.domain.wifi_report_due import ReportDue, ReportTime

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic

VIENNA = ZoneInfo("Europe/Vienna")
SEVEN = ReportTime(time(7), VIENNA)
EPOCH = 1_800_000_000


def _at(day: date, clock: str, *, fold: int = 0) -> int:
    hour, minute = (int(part) for part in clock.split(":"))
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=VIENNA, fold=fold).timestamp())


# --- the latest day due ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("clock", "day"),
    [("00:00", 3), ("06:59", 3), ("07:00", 4), ("23:59", 4)],
)
def test_yesterday_is_due_from_the_time_of_day_on(clock: str, day: int) -> None:
    assert SEVEN.latest(_at(date(2026, 12, 5), clock)) == date(2026, 12, day)


def test_a_time_the_clock_skips_is_due_once_the_clock_was_set_forward() -> None:
    # 02:30 does not exist on this day: 01:59 is followed by 03:00.
    early = ReportTime(time(2, 30), VIENNA)
    day = date(2026, 3, 29)
    assert early.latest(_at(day, "01:59")) == date(2026, 3, 27)
    assert early.latest(_at(day, "03:30")) == date(2026, 3, 28)


def test_a_time_that_comes_twice_is_due_from_its_first_coming_on() -> None:
    early = ReportTime(time(2, 30), VIENNA)
    day = date(2026, 10, 25)
    assert early.latest(_at(day, "02:29")) == date(2026, 10, 23)
    assert early.latest(_at(day, "02:30")) == date(2026, 10, 24)
    # The second 02:10 comes after the first 02:30.
    assert early.latest(_at(day, "02:10", fold=1)) == date(2026, 10, 24)


def test_the_host_s_own_zone_is_read_when_none_is_set() -> None:
    now = _at(date(2026, 12, 5), "12:00")
    today = datetime.fromtimestamp(now).astimezone().date()
    assert (today - ReportTime(time(0), None).latest(now)).days == 1


# --- what is owed -------------------------------------------------------------------------------


def test_switched_on_at_nine_the_first_report_comes_the_next_morning() -> None:
    day = date(2026, 12, 5)
    first = SEVEN.due(None, now=_at(day, "09:00"))
    assert first == ReportDue(settle=date(2026, 12, 4))
    assert SEVEN.due(first.settle, now=_at(day, "23:59")) == ReportDue()
    assert SEVEN.due(first.settle, now=_at(date(2026, 12, 6), "07:00")) == ReportDue(day=day)


def test_switched_on_at_six_the_first_report_comes_at_seven_the_same_day() -> None:
    day = date(2026, 12, 5)
    first = SEVEN.due(None, now=_at(day, "06:00"))
    assert first == ReportDue(settle=date(2026, 12, 3))
    assert SEVEN.due(first.settle, now=_at(day, "07:00")) == ReportDue(day=date(2026, 12, 4))


def test_after_days_without_a_report_only_the_latest_is_owed() -> None:
    assert SEVEN.due(date(2026, 12, 1), now=_at(date(2026, 12, 5), "11:00")) == ReportDue(day=date(2026, 12, 4))


def test_after_days_without_a_report_the_one_owed_before_seven_is_for_the_day_before_yesterday() -> None:
    day = date(2026, 12, 5)
    owed = SEVEN.due(date(2026, 12, 1), now=_at(day, "00:30"))
    assert owed == ReportDue(day=date(2026, 12, 3))
    assert SEVEN.due(owed.day, now=_at(day, "07:00")) == ReportDue(day=date(2026, 12, 4))


def test_a_record_from_a_clock_that_ran_ahead_is_taken_back_without_a_report() -> None:
    now = _at(date(2026, 12, 5), "11:00")
    assert SEVEN.due(date(2027, 6, 1), now=now) == ReportDue(settle=date(2026, 12, 4))


@pytest.mark.parametrize(
    ("report_at", "clock"),
    [
        pytest.param(time(9), "08:00", id="report_at moved from 07:00 to 09:00"),
        pytest.param(time(7), "05:00", id="the clock some hours behind after a restart"),
    ],
)
def test_a_day_already_reported_stays_settled_before_its_time_comes_again(report_at: time, clock: str) -> None:
    day = date(2026, 12, 5)
    due = ReportTime(report_at, VIENNA)
    yesterday = date(2026, 12, 4)
    assert due.due(yesterday, now=_at(day, clock)) == ReportDue()
    assert due.due(yesterday, now=_at(day, "10:00")) == ReportDue()


@pytest.mark.parametrize(("clock", "taken_back_to"), [("05:00", 3), ("11:00", 4)])
def test_a_record_from_a_clock_one_day_ahead_is_taken_back(clock: str, taken_back_to: int) -> None:
    today = date(2026, 12, 5)
    assert SEVEN.due(today, now=_at(today, clock)) == ReportDue(settle=date(2026, 12, taken_back_to))


# --- the state ----------------------------------------------------------------------------------


def _saved(tmp_path: Path, state: StoredState) -> tuple[dict[str, object], StoredState]:
    store = FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True)
    with store.lock():
        store.load()
        store.save(state)
        loaded = store.load()
    return json.loads(store.path.read_text(encoding="utf-8")), loaded


def test_a_site_that_never_sampled_writes_no_key(tmp_path: Path) -> None:
    # A release before this one refuses a state file that holds a key it does not know.
    saved, _ = _saved(tmp_path, StoredState.fresh())
    assert "wifi_reported_day" not in saved
    assert saved["schema_version"] == 1


def test_the_settled_day_is_written_as_a_date_and_loads_back(tmp_path: Path) -> None:
    state = dataclasses.replace(StoredState.fresh(), wifi_reported_day=date(2026, 12, 4))
    saved, loaded = _saved(tmp_path, state)
    assert saved["wifi_reported_day"] == "2026-12-04"
    assert loaded == state


@pytest.mark.parametrize("stored", [20_791, 86_400, "2026-12-04T00:00:00", "yesterday"])
def test_a_day_the_watchdog_never_writes_is_a_corrupt_file(tmp_path: Path, stored: object) -> None:
    saved, _ = _saved(tmp_path, StoredState.fresh())
    path = tmp_path / "state" / "state.json"
    path.write_text(json.dumps({**saved, "wifi_reported_day": stored}), encoding="utf-8")
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True)
    with store.lock():
        assert store.load().corrupt_notice is not None


def test_a_day_is_recorded_only_over_the_day_the_pass_read() -> None:
    held = dataclasses.replace(StoredState.fresh(), wifi_reported_day=date(2026, 12, 3))
    assert held.wifi_reported(date(2026, 12, 4), after=date(2026, 12, 3)).wifi_reported_day == date(2026, 12, 4)
    assert held.wifi_reported(date(2026, 12, 4), after=date(2026, 12, 2)) == held
    # Back too: a record from a clock that ran ahead.
    assert held.wifi_reported(date(2026, 12, 1), after=date(2026, 12, 3)).wifi_reported_day == date(2026, 12, 1)
