"""The words ``wifi report --json`` uses for a state."""

from __future__ import annotations

import pytest
from wifi_samples import ATTIC_5, SPEAKER, at, check_failed, lost, off_wifi, reading, refused, report_of, silent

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
