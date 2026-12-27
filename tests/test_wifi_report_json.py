"""The words ``wifi report --json`` uses for a state."""

from __future__ import annotations

import pytest
from wifi_samples import (
    ATTIC_5,
    HALL_5,
    SPEAKER,
    at,
    check_failed,
    filled,
    lost,
    off_wifi,
    reading,
    refused,
    report_of,
    silent,
)

from soundtouch_watchdog.adapters.cli.wifi_report_json import wifi_report_json
from soundtouch_watchdog.domain.wifi_report import HourState

pytestmark = pytest.mark.os_agnostic


def test_an_hour_s_state_is_spelled_as_the_day_s_figures_spell_it() -> None:
    seen = [
        lost(at("01:00")),
        silent(at("02:00")),
        off_wifi(at("03:00")),
        reading(at("04:00")),
        reading(at("05:00"), link=ATTIC_5),
        refused(at("06:00")),
        check_failed(at("07:00")),
    ]
    report = report_of({SPEAKER: seen})
    [speaker] = wifi_report_json(report)["speakers"]
    [day] = speaker["days"]
    states = [hour["state"] for hour in day["hours"][:8]]
    assert states == ["no_samples", "lost", "not_reachable", "not_on_wifi", "ok", "changed", "no_login", "check_failed"]
    # Every state there is was in one of these hours, and each with a figure is found by its word.
    assert {cell.state for cell in report.speakers[0].days[0].cells} == set(HourState)
    assert set(states) - set(day["minutes"]) == {"ok", "changed"}


def test_each_figure_of_a_day_stands_under_its_own_name() -> None:
    seen = [
        reading(at("00:00")),
        reading(at("01:00"), tx_failed=7),
        reading(at("01:01"), tx_failed=12, signal_dbm=-72),
        *(lost(at("02:00") + 60 * minute) for minute in range(3)),
        *(silent(at("03:00") + 60 * minute) for minute in range(2)),
        reading(at("04:00"), link=ATTIC_5, tx_failed=4),
    ]
    told = wifi_report_json(report_of({SPEAKER: filled(seen)}, interval_s=60))
    [speaker] = told["speakers"]
    [day] = speaker["days"]
    hall = {"bssid": HALL_5.bssid, "freq_mhz": 5300, "channel": 60, "others": False}
    attic = {"bssid": ATTIC_5.bssid, "freq_mhz": 5300, "channel": 60, "others": False}
    assert told["sample_interval_s"] == 60
    assert {key: day[key] for key in ("minutes", "mostly_unknown", "tx_failed", "counter_resets")} == {
        "minutes": {
            "lost": 3, "not_reachable": 2, "not_on_wifi": 0, "no_login": 0, "check_failed": 0, "no_samples": 0,
        },
        "mostly_unknown": False,
        "tx_failed": 9,
        "counter_resets": 1,
    }  # fmt: skip
    assert (day["median_dbm"], day["weakest_dbm"]) == (-60, -72)
    dropout = {"at": at("02:00"), "minutes": 3, "lost_samples": 3, "not_reachable_samples": 0}
    silence = {"at": at("03:00"), "minutes": 2, "lost_samples": 0, "not_reachable_samples": 2}
    assert day["dropouts"] == {"count": 1, "first": [dropout]}
    assert day["silences"] == {"count": 1, "first": [silence]}
    assert day["link_changes"]["count"] == 2
    assert day["link_changes"]["first"] == [
        {"at": at("04:00"), "before": hall, "after": attic},
        {"at": at("04:01"), "before": attic, "after": hall},
    ]


def test_a_day_little_is_known_of_says_so() -> None:
    [speaker] = wifi_report_json(report_of({SPEAKER: [reading(at("08:00"))]}, interval_s=300))["speakers"]
    [day] = speaker["days"]
    assert (day["mostly_unknown"], day["too_unknown"]) == (True, True)
