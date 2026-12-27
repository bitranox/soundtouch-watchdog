"""The ``[watchdog.wifi]`` settings: off by default, every bound and both probe-time refusals.

Nothing samples while ``enabled`` is false, yet the values are checked whatever it says: a probe
that cannot fit in one sample interval is refused always, one that outlasts the pass deadline only
while sampling is on (a stop of ``serve`` waits for the running probes). Sampling, like the live
clock repair, keeps the speakers' host keys beside the state file, so a state directory ssh would
read as another path is refused while either is on, naming which.
"""

from __future__ import annotations

import socket
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.cli.config_load import load_config
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, load_watchdog_settings
from soundtouch_watchdog.composition import build_production

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WifiSettings

SERVICE = {"service_url": "http://192.0.2.10:8000"}
REACHABILITY_FILE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "soundtouch_watchdog"
    / "adapters"
    / "config"
    / "defaultconfig.d"
    / "68-watchdog-reachability.toml"
)
#: The defaults as the design's section 10 states them, for the keys this release ships.
DEFAULTS: dict[str, object] = {
    "enabled": False,
    "exclude": (),
    "sample_interval_s": 60,
    "tcp_timeout_s": 3.0,
    "ssh_timeout_s": 30,
    "max_parallel": 8,
    "retention_days": 35,
    "report_at": "07:00",
    "report_days": 7,
    "good_dbm": -65,
    "fair_dbm": -70,
    "weak_dbm": -76,
    "report_unknown_minutes": 120,
    "link_back_minutes": 10,
    "access_point_dns": True,
    "access_points": {},
}
#: Budgets small enough that a 30 s pass deadline outlasts one slow pass (five service calls, a
#: speaker read and a stream probe: 20 s), so the deadline check is the only one that decides.
SHORT_TIMEOUTS = {"service_call_budget_s": 2.0, "speaker_budget_s": 5.0, "stream_budget_s": 5.0}
LIVE_CLOCK_REPAIR = {"enabled": True, "dry_run": False, "kinds": ["clock-reset"]}
WIFI_ON = {"enabled": True}
#: What the state directory refusal names for each user of the speakers' known_hosts.
CLOCK_USES_SSH = "the live clock repair (repair.dry_run and repair.clock.dry_run false) sets clocks over ssh"
WIFI_USES_SSH = "Wi-Fi sampling ([watchdog.wifi] enabled) logs in to the speakers over ssh"


def _settings(**sections: Any) -> WatchdogSettings:
    return load_watchdog_settings({"watchdog": {**SERVICE, **sections}})


def _wifi(**wifi: Any) -> WifiSettings:
    return _settings(wifi=wifi).wifi


def _problems(**sections: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        _settings(**sections)
    return str(refused.value)


# --- defaults -----------------------------------------------------------------------------------


def test_sampling_is_off_by_default_and_the_defaults_are_the_designs() -> None:
    assert WatchdogSettings().wifi.model_dump() == DEFAULTS


def test_the_shipped_reachability_file_carries_the_wifi_table_with_the_models_defaults() -> None:
    shipped = tomllib.loads(REACHABILITY_FILE.read_text(encoding="utf-8"))["watchdog"]["wifi"]
    assert shipped == {**DEFAULTS, "exclude": []}


# --- each bound ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("sample_interval_s", 29),
        ("sample_interval_s", 3601),
        ("tcp_timeout_s", 0),
        ("tcp_timeout_s", -1.0),
        ("tcp_timeout_s", 30.5),
        ("ssh_timeout_s", 4),
        ("ssh_timeout_s", 121),
        ("max_parallel", 0),
        ("max_parallel", 65),
        ("retention_days", 0),
        ("retention_days", 366),
        ("report_days", 0),
        ("report_days", 15),
        ("good_dbm", 1),
        ("weak_dbm", -111),
        ("report_unknown_minutes", 14),
        ("report_unknown_minutes", 721),
        ("link_back_minutes", 0),
        ("link_back_minutes", 60),
    ],
)
def test_a_wifi_value_out_of_range_is_refused_by_its_key(key: str, value: float) -> None:
    assert f"wifi.{key}" in _problems(wifi={key: value})


@pytest.mark.parametrize(
    "wifi",
    [
        {"sample_interval_s": 30, "ssh_timeout_s": 5},
        {"sample_interval_s": 3600},
        {"tcp_timeout_s": 30, "sample_interval_s": 3600},
        {"tcp_timeout_s": 0.1},
        {"ssh_timeout_s": 5},
        {"ssh_timeout_s": 120, "sample_interval_s": 3600},
        {"max_parallel": 1},
        {"max_parallel": 64},
        {"retention_days": 1},
        {"retention_days": 365},
        {"report_days": 1},
        {"report_days": 14},
        {"good_dbm": 0},
        {"weak_dbm": -110},
        {"report_unknown_minutes": 15},
        {"report_unknown_minutes": 720},
    ],
    ids=repr,
)
def test_a_wifi_value_at_its_bound_loads(wifi: dict[str, Any]) -> None:
    # The refusals above also pass for a key the model does not know: this pins that each exists.
    loaded = _wifi(**wifi)
    assert {key: getattr(loaded, key) for key in wifi} == wifi


@pytest.mark.parametrize("interval", [70, 3599], ids=["70", "3599"])
def test_a_sample_interval_that_does_not_divide_the_hour_is_refused(interval: int) -> None:
    problems = _problems(wifi={"sample_interval_s": interval})
    assert "wifi.sample_interval_s" in problems
    assert "must divide 3600" in problems


@pytest.mark.parametrize("interval", [30, 45, 60, 3600])
def test_a_sample_interval_that_divides_the_hour_loads(interval: int) -> None:
    # 45 divides 3600 (80 rounds an hour); the shortest probe keeps the sum check out of the way.
    assert _wifi(sample_interval_s=interval, tcp_timeout_s=1.0, ssh_timeout_s=5).sample_interval_s == interval


# --- one probe must fit in one interval, always -------------------------------------------------


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_a_probe_that_fills_its_interval_is_refused_naming_the_three_values(*, enabled: bool) -> None:
    problems = _problems(wifi={"enabled": enabled, "tcp_timeout_s": 3, "ssh_timeout_s": 57})
    assert "wifi" in problems
    assert (
        "tcp_timeout_s (3) plus ssh_timeout_s (57) must be shorter than sample_interval_s (60): "
        "one speaker's probe must fit in one interval"
    ) in problems


def test_a_probe_just_shorter_than_its_interval_loads() -> None:
    loaded = _wifi(enabled=True, tcp_timeout_s=2.5, ssh_timeout_s=57)
    assert (loaded.tcp_timeout_s, loaded.ssh_timeout_s) == (2.5, 57)


# --- one probe must fit in the pass deadline, while sampling is on -------------------------------


def test_sampling_with_a_probe_longer_than_the_pass_deadline_is_refused_naming_its_keys() -> None:
    problems = _problems(timeouts=SHORT_TIMEOUTS, intervals={"pass_deadline_s": 30}, wifi=WIFI_ON)
    assert (
        "[watchdog.wifi] enabled needs wifi.tcp_timeout_s (3) plus wifi.ssh_timeout_s (30) at most "
        "intervals.pass_deadline_s (30)"
    ) in problems


def test_the_same_probe_loads_while_sampling_is_off() -> None:
    loaded = _settings(timeouts=SHORT_TIMEOUTS, intervals={"pass_deadline_s": 30}, wifi={"enabled": False})
    assert (loaded.intervals.pass_deadline_s, loaded.wifi.enabled) == (30, False)


def test_sampling_with_a_probe_as_long_as_the_pass_deadline_loads() -> None:
    wifi = {**WIFI_ON, "tcp_timeout_s": 25.0, "ssh_timeout_s": 5}
    loaded = _settings(timeouts=SHORT_TIMEOUTS, intervals={"pass_deadline_s": 30}, wifi=wifi)
    assert loaded.wifi.enabled


# --- exclude ------------------------------------------------------------------------------------


def test_excluded_speakers_load_as_names_or_device_ids_without_surrounding_blanks() -> None:
    assert _wifi(exclude=["Speaker 1", " F0F0F0F0F0F1 "]).exclude == ("Speaker 1", "F0F0F0F0F0F1")


@pytest.mark.parametrize("entry", ["", "   "], ids=["empty", "blanks"])
def test_a_blank_exclude_entry_is_refused_naming_its_position(entry: str) -> None:
    problems = _problems(wifi={"exclude": ["Speaker 1", entry]})
    assert "wifi.exclude" in problems
    assert "entry 2 is blank" in problems


@pytest.mark.parametrize("control", [0x1B, 0x0A, 0x202E, 0x2028], ids=["escape", "newline", "bidi", "line-sep"])
def test_an_exclude_entry_with_a_control_character_is_refused_by_position_never_by_its_text(control: int) -> None:
    entry = f"Speaker{chr(control)}Two"
    problems = _problems(wifi={"exclude": [entry]})
    assert "wifi.exclude" in problems
    assert "entry 1 holds a control character or an invisible formatting character" in problems
    assert "Speaker" not in problems


# --- the real loader: a host file and the environment --------------------------------------------


def _loaded_through_the_layers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, host_file: str, environment: dict[str, str]
) -> WatchdogSettings:
    # The host layer is <etc>/<slug>/hosts/<hostname>.toml; LIB_LAYERED_CONFIG_ETC moves <etc>,
    # and HOME and XDG_CONFIG_HOME keep the developer's own user layer out of the result.
    slug = __init__conf__.LAYEREDCONF_SLUG
    hosts = tmp_path / "etc" / slug / "hosts"
    hosts.mkdir(parents=True)
    (hosts / f"{socket.gethostname()}.toml").write_text(host_file, encoding="utf-8")
    monkeypatch.setenv("LIB_LAYERED_CONFIG_ETC", str(tmp_path / "etc"))
    for name in ("HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "user"))
    prefix = slug.upper().replace("-", "_")
    for key, value in environment.items():
        monkeypatch.setenv(f"{prefix}___WATCHDOG__WIFI__{key}", value)
    config, refused = load_config(
        build_production(), profile=None, env_file=str(tmp_path / "absent.env"), set_overrides=()
    )
    assert refused == ""
    return load_watchdog_settings(config.as_dict())


@pytest.mark.usefixtures("clear_config_cache")
def test_sampling_switched_on_in_a_host_file_loads_with_the_environments_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host_file = '[watchdog]\nservice_url = "http://192.0.2.10:8000"\n\n[watchdog.wifi]\nenabled = true\n'
    environment = {"EXCLUDE": '["Speaker 2"]', "TCP_TIMEOUT_S": "2.5"}
    wifi = _loaded_through_the_layers(monkeypatch, tmp_path, host_file=host_file, environment=environment).wifi
    assert (wifi.enabled, wifi.exclude, wifi.tcp_timeout_s, wifi.sample_interval_s) == (True, ("Speaker 2",), 2.5, 60)


@pytest.mark.usefixtures("clear_config_cache")
def test_an_interval_from_the_environment_that_does_not_divide_the_hour_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host_file = "[watchdog.wifi]\nenabled = true\n"
    with pytest.raises(ValidationError) as refused:
        _loaded_through_the_layers(monkeypatch, tmp_path, host_file=host_file, environment={"SAMPLE_INTERVAL_S": "70"})
    assert "wifi.sample_interval_s" in str(refused.value)


# --- the speakers' known_hosts ------------------------------------------------------------------


def _state_ssh_misreads(tmp_path: Path) -> dict[str, str]:
    # ssh reads '%' in its UserKnownHostsFile option as a token.
    return {"directory": str(tmp_path / "100%")}


def test_a_state_directory_ssh_would_misread_is_refused_while_only_sampling_is_on(tmp_path: Path) -> None:
    problems = _problems(state=_state_ssh_misreads(tmp_path), wifi=WIFI_ON)
    assert f"{WIFI_USES_SSH}, and state.directory cannot hold its known_hosts" in problems
    assert "clock" not in problems
    assert "a percent sign" in problems


def test_a_state_directory_ssh_would_misread_names_both_users_while_both_are_on(tmp_path: Path) -> None:
    problems = _problems(
        state=_state_ssh_misreads(tmp_path),
        wifi=WIFI_ON,
        repair=LIVE_CLOCK_REPAIR,
        intervals={"pass_deadline_s": 400},
    )
    assert f"{CLOCK_USES_SSH} and {WIFI_USES_SSH}, and state.directory cannot hold their known_hosts" in problems


def test_a_state_directory_ssh_would_misread_loads_while_nothing_runs_ssh(tmp_path: Path) -> None:
    assert _settings(state=_state_ssh_misreads(tmp_path), wifi={"enabled": False}).state.directory.endswith("100%")


# --- the daily report ---------------------------------------------------------------------------

RADIO = "00:00:5e:00:53:1c"


@pytest.mark.parametrize("at", ["24:00", "07:60", "7:00", "07:00\n", "0700", "", f"{chr(0x0660)}7:00"], ids=ascii)
def test_a_report_time_that_is_no_time_of_day_is_refused(at: str) -> None:
    problems = _problems(wifi={"report_at": at})
    assert "wifi.report_at" in problems
    assert 'must be a time of day as "HH:MM", 00:00 to 23:59' in problems


@pytest.mark.parametrize("at", ["00:00", "19:59", "23:59"])
def test_a_time_of_day_loads(at: str) -> None:
    assert _wifi(report_at=at).report_at == at


def test_a_report_as_long_as_the_retention_is_refused_while_sampling_is_on() -> None:
    problems = _problems(wifi={**WIFI_ON, "report_days": 7, "retention_days": 7})
    assert "report_days (7) must be below retention_days (7)" in problems


def test_a_report_a_day_shorter_than_the_retention_loads() -> None:
    assert _wifi(**WIFI_ON, report_days=7, retention_days=8).retention_days == 8


def test_a_short_retention_loads_while_sampling_is_off() -> None:
    # The shipped file always sets report_days, so a site that keeps two days and samples nothing must still start.
    assert _wifi(retention_days=2).report_days == 7


@pytest.mark.parametrize(
    "levels",
    [{"good_dbm": -70}, {"fair_dbm": -65}, {"fair_dbm": -76}, {"weak_dbm": -60}],
    ids=["good-equals-fair", "fair-equals-good", "fair-equals-weak", "weak-above-both"],
)
def test_signal_levels_out_of_order_are_refused(levels: dict[str, int]) -> None:
    assert "must fall in that order" in _problems(wifi=levels)


def test_an_access_point_is_named_by_its_radio_address_in_any_spelling() -> None:
    named = _wifi(access_points={"00-00-5E-00-53-1C": " hall ", "00:00:5e:00:53:1f": "attic"}).access_points
    assert named == {RADIO: "hall", "00:00:5e:00:53:1f": "attic"}


@pytest.mark.parametrize(
    ("access_points", "problem"),
    [
        ({"00:00:5e:00:53": "hall"}, "entry 1: its key must be a radio address of six hex pairs"),
        ({f"{RADIO}\n:": "hall"}, "entry 1: its key must be a radio address of six hex pairs"),
        ({RADIO: "hall", "1c": "attic"}, "entry 2: its key must be a radio address of six hex pairs"),
        ({RADIO: "hall", RADIO.upper(): "attic"}, "entry 2 names a radio address an entry before it names already"),
        ({RADIO: "  "}, "entry 1: its name must have 1 to 32 characters"),
        ({RADIO: "h" * 33}, "entry 1: its name must have 1 to 32 characters"),
        ({RADIO: f"ha{chr(0x202E)}ll"}, "entry 1: its name must have 1 to 32 characters"),
    ],
    ids=["too-short", "newline", "second", "twice", "blank", "long", "bidi"],
)
def test_a_bad_access_point_entry_is_refused_by_its_position(access_points: dict[str, str], problem: str) -> None:
    problems = _problems(wifi={"access_points": access_points})
    assert "wifi.access_points" in problems
    assert problem in problems


def test_more_access_points_than_a_site_has_are_refused() -> None:
    entries = {f"00:00:1e:00:{high:02x}:{low:02x}": "hall" for high in range(2) for low in range(256)}
    assert "wifi.access_points" in _problems(wifi={"access_points": dict(list(entries.items())[:257])})
    assert len(_wifi(access_points=dict(list(entries.items())[:256])).access_points) == 256
