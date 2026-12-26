"""The Wi-Fi report's settings reach the report."""

from __future__ import annotations

from datetime import time
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest
from wifi_samples import DAY, HALL_5, VIENNA, at

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    StateSettings,
    WatchdogSettings,
    WifiSettings,
    state_file,
    wifi_report_config,
)
from soundtouch_watchdog.adapters.memory.access_points import NamedAccessPoints
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.wifi_report import WifiReportConfig
from soundtouch_watchdog.composition import wifi_report_builder
from soundtouch_watchdog.domain.wifi import Sample, SshOutcome
from soundtouch_watchdog.domain.wifi_report import SignalLimits, day_windows
from soundtouch_watchdog.domain.wifi_report_due import ReportTime

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic


def test_every_setting_of_the_report_reaches_it() -> None:
    wifi = WifiSettings(
        report_at="09:30",
        report_days=3,
        sample_interval_s=120,
        good_dbm=-50,
        fair_dbm=-61,
        weak_dbm=-72,
        report_unknown_minutes=45,
        access_points={HALL_5.bssid: "hall"},
    )
    settings = WatchdogSettings(alerts=AlertSettings(site="home", timezone="Europe/Vienna"), wifi=wifi)
    assert wifi_report_config(settings) == WifiReportConfig(
        site="home",
        due=ReportTime(time(9, 30), ZoneInfo("Europe/Vienna")),
        days=3,
        interval_s=120,
        limits=SignalLimits(good=-50, fair=-61, weak=-72),
        unknown_minutes=45,
        access_points={HALL_5.bssid: "hall"},
    )


@pytest.mark.parametrize("looked_up", [True, False])
def test_access_points_are_looked_up_only_while_the_setting_is_on(tmp_path: Path, *, looked_up: bool) -> None:
    settings = WatchdogSettings(
        state=StateSettings(directory=str(tmp_path)), wifi=WifiSettings(access_point_dns=looked_up)
    )
    with WatchdogDb.open(state_file(settings.state).parent / DB_FILE_NAME) as database:
        database.write_round([_sample()])
    names = NamedAccessPoints({HALL_5.bssid: "ap-hall"})
    report = wifi_report_builder(names=names)(settings, windows=day_windows(DAY, days=1, tz=VIENNA))
    assert report.access_points == ({HALL_5.bssid: "ap-hall"} if looked_up else {})
    assert len(names.asked) == looked_up


def _sample() -> Sample:
    return Sample(
        device_id="F0F000000001",
        ts=at("08:00"),
        name="Speaker A",
        ip="192.0.2.21",
        reachable=True,
        ssh_outcome=SshOutcome.OK,
        connected=True,
        bssid=HALL_5.bssid,
        ssid="Example-SSID",
        freq_mhz=HALL_5.freq_mhz,
        signal_dbm=-61,
        signal_avg_dbm=-60,
        tx_bitrate_mbit=65.0,
        rx_bitrate_mbit=72.2,
        tx_retries=3,
        tx_failed=1,
        tx_packets=1000,
        rx_packets=2000,
        inactive_ms=40,
        error=None,
        took_ms=700,
    )
