"""``wifi report``, run end to end over a real database: its text, its envelope and its exit codes."""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pydantic_core
import pytest
from lib_layered_config import Config
from wifi_samples import HALL_5, at

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, state_file
from soundtouch_watchdog.adapters.memory.serve import ServeDoubles
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.errors import (
    WIFI_STORE_REFUSALS,
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    StoreFault,
    WifiStoreError,
)
from soundtouch_watchdog.domain.wifi import Sample, SshOutcome

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.os_linux

NOW = at("09:00", date(2026, 12, 5))


def _sample(ts: int) -> Sample:
    return Sample(
        device_id="F0F000000001",
        ts=ts,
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


def _data(tmp_path: Path) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "alerts": {"site": "home", "timezone": "Europe/Vienna"},
            "state": {"directory": str(tmp_path / "state")},
        }
    }


def _database(tmp_path: Path, *minutes: int) -> Path:
    """The state directory as serve leaves it, with one sample at each of ``minutes``."""
    path = _state(tmp_path).parent / DB_FILE_NAME
    with WatchdogDb.open(path) as database:
        database.write_round([_sample(ts) for ts in minutes])
    return path


def _state(tmp_path: Path) -> Path:
    settings = load_watchdog_settings(_data(tmp_path))
    store = FileStateStore(state_file(settings.state), clock=FixedClock(NOW), create=True)
    with store.lock():
        store.save(store.load())
    return store.path


def _services(
    tmp_path: Path, doubles: ServeDoubles | None = None, *, data: dict[str, Any] | None = None
) -> Callable[[], AppServices]:
    config = Config(_data(tmp_path) if data is None else data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(build_testing(now=NOW, doubles=doubles), get_config=get_config)


def _run(runner: CliRunner, tmp_path: Path, *args: str, doubles: ServeDoubles | None = None) -> Result:
    return runner.invoke(cli_mod.cli, ["wifi", "report", *args], obj=_services(tmp_path, doubles))


def _refusal(result: Result) -> tuple[bool, str, str]:
    envelope = pydantic_core.from_json(result.stdout)
    return envelope["ok"], envelope["command"], envelope["error"]["kind"]


def test_the_default_is_the_report_s_days_up_to_yesterday(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00"), at("08:01"))
    result = _run(cli_runner, tmp_path)
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("Wi-Fi per speaker and day on home, 2026-11-28 to 2026-12-04.\n")
    assert "Speaker A" in result.stdout
    assert "  2026-12-04  --------.---------------  lost 0  slow 0  links " in result.stdout


@pytest.mark.parametrize("days", ["0", "366"])
def test_days_outside_one_to_a_year_are_refused(cli_runner: CliRunner, tmp_path: Path, days: str) -> None:
    _database(tmp_path, at("08:00"))
    result = _run(cli_runner, tmp_path, "--days", days)
    assert result.exit_code == 2
    assert "1<=x<=365" in result.output


def test_a_year_of_days_is_covered(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00"))
    assert ", 2025-12-05 to 2026-12-04." in _run(cli_runner, tmp_path, "--days", "365").stdout


def test_days_and_since_choose_the_window(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00"))
    assert ", 2026-12-03 to 2026-12-04." in _run(cli_runner, tmp_path, "--days", "2").stdout
    assert ", 2026-12-02 to 2026-12-04." in _run(cli_runner, tmp_path, "--since", "2026-12-02T08:00").stdout


def test_the_envelope_holds_each_day_with_its_hours_and_events(cli_runner: CliRunner, tmp_path: Path) -> None:
    doubles = ServeDoubles()
    doubles.access_points.names[HALL_5.bssid] = "ap-hall"
    _database(tmp_path, at("08:00"))
    result = _run(cli_runner, tmp_path, "--days", "1", "--json", doubles=doubles)
    assert result.exit_code == 0, result.output
    envelope = pydantic_core.from_json(result.stdout)
    assert (envelope["ok"], envelope["command"], envelope["skipped"]) == (True, "wifi report", [])
    data = envelope["data"]
    assert data["access_points"] == {HALL_5.bssid: "ap-hall"}
    [speaker] = data["speakers"]
    [day] = speaker["days"]
    assert (speaker["name"], day["day"], day["samples"], day["expected"]) == ("Speaker A", "2026-12-04", 1, 1440)
    link = {"bssid": HALL_5.bssid, "freq_mhz": HALL_5.freq_mhz, "channel": HALL_5.channel, "others": False}
    assert day["hours"][8] == {"hour": 8, "state": "ok", "median_dbm": -61, "link": link}
    assert day["dropouts"] == {"count": 0, "first": []}


def test_the_envelope_tells_how_a_day_was_spent_in_minutes(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _state(tmp_path).parent / DB_FILE_NAME
    no_answer = {"bssid": None, "freq_mhz": None, "signal_dbm": None}
    offline = {"ssh_outcome": SshOutcome.OK, "connected": False, **no_answer}
    refused = {"ssh_outcome": SshOutcome.REFUSED, "connected": None, "error": "login refused", **no_answer}
    failed = {"ssh_outcome": SshOutcome.UNUSABLE, "connected": None, "error": "sh: iw: not found", **no_answer}
    start = at("00:00")
    with WatchdogDb.open(path) as database:
        for index in range(288):
            changed = offline if index < 4 else refused if index < 10 else failed if index < 13 else {}
            if index < 256:
                database.write_round([dataclasses.replace(_sample(start + 300 * index), **changed)])
    [day] = pydantic_core.from_json(_run(cli_runner, tmp_path, "--days", "1", "--json").stdout)["data"]["speakers"][0][
        "days"
    ]
    trouble = {"not_on_wifi": 20, "no_login": 30, "check_failed": 15, "no_samples": 160}
    assert day["minutes"] == {"lost": 0, "not_reachable": 0, **trouble}
    assert (day["no_login_samples"], day["check_failed_samples"]) == (6, 3)
    assert (day["login_error"], day["check_error"]) == ("login refused", "sh: iw: not found")
    assert day["hours"][1]["state"] == "check_failed"
    assert (day["samples"], day["expected"], day["sample_intervals_s"]) == (256, 288, [300])
    assert (day["not_on_wifi_samples"], day["mostly_unknown"], day["too_unknown"]) == (4, False, True)
    assert day["hours"][0]["state"] == "not_on_wifi"


def test_every_count_of_the_envelope_says_whether_it_counts_minutes_or_samples(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    data["watchdog"]["wifi"] = {"sample_interval_s": 300}
    path = _state(tmp_path).parent / DB_FILE_NAME
    lost = {"reachable": False, "ssh_outcome": SshOutcome.LOST, "bssid": None, "freq_mhz": None, "signal_dbm": None}
    with WatchdogDb.open(path) as database:
        database.write_round([dataclasses.replace(_sample(at("08:00") + 300 * i), **lost) for i in range(3)])
    result = cli_runner.invoke(
        cli_mod.cli, ["wifi", "report", "--days", "1", "--json"], obj=_services(tmp_path, data=data)
    )
    [speaker] = pydantic_core.from_json(result.stdout)["data"]["speakers"]
    [day] = speaker["days"]
    assert day["dropouts"]["first"] == [
        {"at": at("08:00"), "minutes": 15, "lost_samples": 3, "not_reachable_samples": 0}
    ]
    assert (day["lost_samples"], day["not_reachable_samples"], day["no_login_samples"]) == (3, 0, 0)


def test_the_envelope_names_no_radio_for_the_ones_past_the_twelfth(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _state(tmp_path).parent / DB_FILE_NAME
    radios = [f"00:00:5e:00:53:{index:02x}" for index in range(13)]
    with WatchdogDb.open(path) as database:
        samples = [dataclasses.replace(_sample(at("08:00") + 60 * i), bssid=radio) for i, radio in enumerate(radios)]
        database.write_round(samples)
    result = _run(cli_runner, tmp_path, "--days", "1", "--json")
    [speaker] = pydantic_core.from_json(result.stdout)["data"]["speakers"]
    rest = {"bssid": None, "freq_mhz": None, "channel": None, "others": True}
    assert speaker["days"][0]["links"][-1] == {**rest, "samples": 1}
    assert '"channel": -' not in result.stdout


def test_no_sample_in_the_days_is_exit_1(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00", date(2026, 11, 1)))
    result = _run(cli_runner, tmp_path)
    assert result.exit_code == 1, result.output
    assert "No sample was recorded in these days" in result.stdout
    as_json = _run(cli_runner, tmp_path, "--json")
    assert as_json.exit_code == 1
    assert pydantic_core.from_json(as_json.stdout)["ok"] is False


def test_no_database_yet_is_exit_2_and_none_is_made(cli_runner: CliRunner, tmp_path: Path) -> None:
    state = _state(tmp_path)
    result = _run(cli_runner, tmp_path, "--json")
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "store")
    assert "no database at" in result.stderr
    assert not (state.parent / DB_FILE_NAME).exists()


def test_a_database_a_newer_release_wrote_is_exit_2(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _database(tmp_path)
    connection = sqlite3.connect(path)
    connection.execute("INSERT INTO schema_version (version, applied_at) VALUES (99, 0)")
    connection.commit()
    connection.close()
    result = _run(cli_runner, tmp_path, "--json")
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "store")
    assert "newer than" in result.stderr


def test_a_file_that_is_no_database_is_exit_2(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _state(tmp_path).parent / DB_FILE_NAME
    path.write_bytes(b"no database at all" * 100)
    result = _run(cli_runner, tmp_path)
    assert result.exit_code == 2, result.output
    assert "the Wi-Fi store refused (damaged)" in result.stderr


def test_a_damaged_sample_is_exit_2_with_the_envelope(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _database(tmp_path, at("08:00"), at("08:01"))
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("UPDATE sample SET signal_dbm = 'weak' WHERE ts = ?", (at("08:01"),))
    connection.close()
    result = _run(cli_runner, tmp_path, "--json")
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "store")
    assert "the Wi-Fi store refused (damaged): a stored sample holds no valid signal_dbm" in result.stderr


STORE = Path("/state/watchdog.sqlite")


REFUSALS = (
    DatabaseMissingError(STORE),
    DatabaseNewerError(STORE, stored=2, known=1),
    DatabaseOlderError(STORE, stored=0, known=1),
    SqliteTooOldError((3, 29, 0), floor=(3, 30, 0)),
    WifiStoreError("database is locked", fault=StoreFault.BUSY),
)


def test_every_refusal_of_the_store_is_tried_below() -> None:
    assert set(map(type, REFUSALS)) == set(WIFI_STORE_REFUSALS)


@pytest.mark.parametrize("refusal", REFUSALS, ids=lambda refusal: type(refusal).__name__)
def test_every_refusal_of_the_store_is_told_as_one(cli_runner: CliRunner, tmp_path: Path, refusal: Exception) -> None:
    _database(tmp_path, at("08:00"))
    services = _services(tmp_path)

    def refused() -> AppServices:
        def build(*_args: Any, **_kwargs: Any) -> Any:
            raise refusal

        return dataclasses.replace(services(), build_wifi_report=build)

    result = cli_runner.invoke(cli_mod.cli, ["wifi", "report", "--json"], obj=refused)
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "store")


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (("--since", "soon"), "--since: 'soon' is no ISO date such as 2026-12-01 or 2026-12-01T14:00"),
        (("--since", "2026-12-05"), "--since: '2026-12-05' is not before today: the report ends at today's midnight"),
        (("--since", "2026-12-01", "--days", "2"), "--since: give --since or --days, not both"),
    ],
)
def test_a_start_that_gives_no_days_is_exit_2(
    cli_runner: CliRunner, tmp_path: Path, args: tuple[str, ...], says: str
) -> None:
    _database(tmp_path, at("08:00"))
    result = _run(cli_runner, tmp_path, *args, "--json")
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "usage")
    assert f"Error: {says}" in result.stderr


def test_without_a_state_file_it_is_a_configuration_to_fix(cli_runner: CliRunner, tmp_path: Path) -> None:
    result = _run(cli_runner, tmp_path, "--json")
    assert result.exit_code == 78, result.output
    assert _refusal(result) == (False, "wifi report", "config")


def test_a_failure_of_the_command_itself_is_exit_2(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00"))
    services = _services(tmp_path)

    def broken() -> AppServices:
        def build(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("boom")

        return dataclasses.replace(services(), build_wifi_report=build)

    result = cli_runner.invoke(cli_mod.cli, ["wifi", "report", "--json"], obj=broken)
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "internal")
