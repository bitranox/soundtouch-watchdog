"""The watchdog's settings: intervals, thresholds, alerts, heartbeat and state, parsed once.

Every command reads them through the one loader, so a value one command refuses is refused by all,
each problem named by its key. The alert policy is BUILT from them, so a threshold, cooldown or
hold lives in exactly one place: the shipped defaults file, which must equal the model's defaults.
"""

from __future__ import annotations

import dataclasses
import socket
import tomllib
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

import platformdirs
import pydantic_core
import pytest
from lib_layered_config import REDACTED_PLACEHOLDER, Config
from pydantic import SecretStr, ValidationError

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import (
    Thresholds,
    WatchdogSettings,
    alert_policy,
    load_watchdog_settings,
    pass_config,
    serve_config,
    state_file,
)
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.message_part import MessageLevel

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from soundtouch_watchdog.adapters.memory.site import FakeSite

K = FindingKind
SERVICE = {"service_url": "http://192.0.2.10:8000"}
COMPANIONS_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "soundtouch_watchdog" / "adapters" / "config" / "defaultconfig.d"
)
REPAIR_FILE = COMPANIONS_DIR / "66-watchdog-repair.toml"
MESSAGES_FILE = COMPANIONS_DIR / "64-watchdog-messages.toml"
REACHABILITY_FILE = COMPANIONS_DIR / "68-watchdog-reachability.toml"

#: Each shipped watchdog companion and the tables that hold a value in it: one file per group, and
#: every table in exactly one file, so the owner finds a setting by its group.
SHIPPED_GROUPS: dict[str, set[str]] = {
    "60-watchdog-site.toml": {"watchdog", "watchdog.admin", "watchdog.state"},
    "61-watchdog-intervals.toml": {"watchdog.intervals"},
    "62-watchdog-timeouts.toml": {"watchdog.timeouts"},
    "63-watchdog-alerting.toml": {"watchdog.thresholds", "watchdog.alerts"},
    "64-watchdog-messages.toml": {"watchdog.messages", "watchdog.messages.email", "watchdog.messages.ntfy"},
    "65-watchdog-notifiers.toml": {"watchdog.ntfy", "watchdog.heartbeat"},
    "66-watchdog-repair.toml": {
        "watchdog.repair",
        "watchdog.repair.account",
        "watchdog.repair.clock",
        "watchdog.repair.short",
        "watchdog.repair.wedged",
    },
    "67-watchdog-service-manager.toml": {"watchdog.service_manager"},
    "68-watchdog-reachability.toml": {"watchdog.ssh", "watchdog.wifi"},
    "69-watchdog-api.toml": {"watchdog.api"},
}


def _watchdog_companions() -> list[Path]:
    return sorted(COMPANIONS_DIR.glob("6*-watchdog*.toml"))


def _tables_with_values(table: Mapping[str, Any], name: str = "") -> set[str]:
    # The dotted names of the tables that set at least one value; the document root has none.
    found: set[str] = {name} if name and any(not isinstance(value, Mapping) for value in table.values()) else set()
    for key, value in table.items():
        if isinstance(value, Mapping):
            child = f"{name}.{key}" if name else key
            found |= _tables_with_values(cast("Mapping[str, Any]", value), child)
    return found


def _shipped_groups() -> dict[str, set[str]]:
    return {
        path.name: _tables_with_values(tomllib.loads(path.read_text(encoding="utf-8")))
        for path in _watchdog_companions()
    }


#: Plan decision 12: `unreachable` 18 is the guard's measured value, the rest provisional until C2.
DECISION_12 = {
    K.UNREACHABLE: 18,
    K.WIFI_LINK: 20,
    K.SHORT: 1,
    K.ACCOUNT_SHORT: 1,
    K.DISAGREES: 2,
    K.WEDGED: 2,
    K.FELL_OFF: 2,
    K.CLOCK_RESET: 2,
    K.STATION_DEAD: 2,
    K.SERVICE_DOWN: 3,
    K.DEVICE_ENTRY_UNREADABLE: 1,
    K.UNREGISTERED: 1,
    K.NOTIFIER_FAILING: 3,
    # registry-foreign 2 is provisional like the rest; absolute-location never alerts (the fixed
    # threshold of a silent kind).
    K.REGISTRY_FOREIGN: 2,
    # registry-entry-missing 2 like registry-foreign, its sibling over the same registry body;
    # registry-unreadable 3 like service-down: the service restarts nightly, and one unreadable
    # reading after it must not alert.
    K.REGISTRY_ENTRY_MISSING: 2,
    K.REGISTRY_UNREADABLE: 3,
    K.ABSOLUTE_LOCATION: 1,
    # no-speakers 3, like service-down: the service failing at its job, and one empty list after
    # an AfterTouch restart must not alert.
    K.NO_SPEAKERS: 3,
}


def _settings(**sections: Any) -> WatchdogSettings:
    return load_watchdog_settings({"watchdog": {**SERVICE, **sections}})


def _problems(**sections: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        _settings(**sections)
    return str(refused.value)


# --- one source for every value ----------------------------------------------------------------


def _flat(section: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in section.items():
        if isinstance(value, Mapping):
            flat.update(_flat(cast("Mapping[str, Any]", value), f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = _toml_form(value)
    return flat


def _toml_form(value: object) -> object:
    # The model holds a TOML array as a tuple, of enum members where the items are kinds.
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, tuple):
        return [item.value if isinstance(item, Enum) else item for item in cast("tuple[object, ...]", value)]
    return value


def _merged(base: Mapping[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    # The defaults are shipped as companion files, each holding some tables of the one section.
    merged = dict(base)
    for key, value in extra.items():
        held = merged.get(key)
        both_tables = isinstance(held, Mapping) and isinstance(value, Mapping)
        merged[key] = (
            _merged(cast("Mapping[str, Any]", held), cast("Mapping[str, Any]", value)) if both_tables else value
        )
    return merged


def test_the_shipped_defaults_file_states_every_setting_with_the_models_default() -> None:
    # Every key is in a shipped file (they are the owner's reference), with the value the model
    # falls back to: a value changed in one place only would make `config` show one policy and
    # `serve` run another.
    merged: dict[str, Any] = {}
    for path in _watchdog_companions():
        merged = _merged(merged, tomllib.loads(path.read_text(encoding="utf-8"))["watchdog"])
    assert _flat(merged) == _flat(WatchdogSettings().model_dump())


def test_each_watchdog_group_has_its_own_shipped_file() -> None:
    assert _shipped_groups() == SHIPPED_GROUPS


def test_no_table_is_shipped_in_two_files() -> None:
    # Judged on the files themselves, not on SHIPPED_GROUPS: a table split over two files would
    # make the owner edit one and miss the other.
    counted: dict[str, int] = {}
    for tables in _shipped_groups().values():
        for table in tables:
            counted[table] = counted.get(table, 0) + 1
    assert counted, "control: the shipped files set values"
    assert [table for table, count in counted.items() if count > 1] == []


def test_the_shipped_defaults_file_carries_the_clock_repair_table_with_the_models_defaults() -> None:
    # The comparison above passes when neither side has the table; this pins that both do.
    shipped = tomllib.loads(REPAIR_FILE.read_text(encoding="utf-8"))["watchdog"]["repair"]["clock"]
    model = _flat(WatchdogSettings().repair.clock.model_dump())
    assert (
        shipped
        == model
        == {
            "dry_run": False,
            "ntp_servers": [],
            "fallback_server": "pool.ntp.org",
            "ssh_timeout_s": 30,
        }
    )


def test_the_shipped_defaults_file_carries_the_ssh_table_with_the_models_defaults() -> None:
    shipped = tomllib.loads(REACHABILITY_FILE.read_text(encoding="utf-8"))["watchdog"]["ssh"]
    assert shipped == _flat(WatchdogSettings().ssh.model_dump()) == {"user": "root", "binary": "ssh"}


def test_a_fallback_server_a_shell_could_read_as_more_is_refused() -> None:
    assert "repair.clock.fallback_server" in _problems(repair={"clock": {"fallback_server": "a;b"}})


def test_no_fallback_server_and_no_ntp_servers_is_refused_naming_both_and_the_gateway() -> None:
    # The default gateway is looked up at repair time and may be absent: then nothing would be left
    # to try, so a site that relies on its gateway lists it in ntp_servers.
    problems = _problems(repair={"clock": {"fallback_server": ""}})
    assert "repair.clock.fallback_server" in problems
    assert "ntp_servers" in problems
    assert "gateway" in problems


def test_no_fallback_server_loads_while_ntp_servers_names_one() -> None:
    clock = _settings(repair={"clock": {"fallback_server": "", "ntp_servers": ["192.0.2.1"]}}).repair.clock
    assert (clock.fallback_server, clock.ntp_servers) == ("", ("192.0.2.1",))


def test_a_fallback_server_of_ones_own_loads() -> None:
    assert _settings(repair={"clock": {"fallback_server": "time.example.com"}}).repair.clock.fallback_server == (
        "time.example.com"
    )


def test_the_shipped_messages_file_switches_clock_repair_reports_for_both_notifiers() -> None:
    # The comparison above passes when neither side has the key; this pins that both tables do,
    # and that the owner's reference explains it as its neighbours are explained.
    text = MESSAGES_FILE.read_text(encoding="utf-8")
    tables = tomllib.loads(text)["watchdog"]["messages"]
    assert (tables["email"]["repairs"], tables["ntfy"]["repairs"]) == ("on_error", "on_error")
    assert WatchdogSettings().messages.email.repairs is MessageLevel.ON_ERROR
    email = text[text.index("[watchdog.messages.email]") : text.index("[watchdog.messages.ntfy]")]
    explained = email[: email.index('\nrepairs = "on_error"')].rsplit("\n\n", 1)[-1]
    assert explained.startswith("# Purpose: ")
    assert explained.splitlines()[-1] == '# Type: "always", "on_error" or "never"'


def test_the_default_policy_is_plan_decision_12() -> None:
    policy = alert_policy(WatchdogSettings())
    assert dict(policy.thresholds) == DECISION_12
    assert (policy.cooldown_s, policy.confirm_hold_s) == (6 * 3600, 300)


def test_every_kind_that_alerts_has_its_own_threshold_setting_and_no_other_does() -> None:
    # A new kind fails here until it gets a setting; `unregistered` never alerts, so a threshold
    # for it would be a knob that does nothing.
    assert set(Thresholds.model_fields) == {kind.value.replace("-", "_") for kind in FindingKind if kind.alerts}
    assert set(alert_policy(WatchdogSettings()).thresholds) == set(FindingKind)


def test_a_threshold_set_in_the_config_reaches_the_policy() -> None:
    settings = _settings(thresholds={"unreachable": 24, "service_down": 5}, alerts={"cooldown_s": 3600})
    policy = alert_policy(settings)
    assert (policy.thresholds[K.UNREACHABLE], policy.thresholds[K.SERVICE_DOWN]) == (24, 5)
    assert policy.cooldown_s == 3600


@pytest.mark.parametrize(
    ("sections", "key"),
    [
        ({"thresholds": {"unreachable": 0}}, "thresholds.unreachable"),
        ({"thresholds": {"unreachabel": 3}}, "thresholds.unreachabel"),
        ({"alerts": {"cooldown_s": -1}}, "alerts.cooldown_s"),
        ({"intervals": {"site_pass_s": 30}}, "intervals.site_pass_s"),
    ],
    ids=["threshold-zero", "threshold-misspelt", "cooldown-negative", "pass-too-often"],
)
def test_a_value_the_policy_cannot_use_is_refused_by_its_key(sections: dict[str, Any], key: str) -> None:
    assert key in _problems(**sections)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stream_max_redirects", -1),
        ("stream_max_redirects", 21),
        ("service_max_bytes", 65_535),
        ("service_max_bytes", 67_108_865),
    ],
)
def test_a_read_limit_out_of_range_is_refused_by_its_key(key: str, value: int) -> None:
    assert f"timeouts.{key}" in _problems(timeouts={key: value})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stream_max_redirects", 0),
        ("stream_max_redirects", 20),
        ("service_max_bytes", 65_536),
        ("service_max_bytes", 67_108_864),
    ],
)
def test_a_read_limit_at_its_bound_loads(key: str, value: int) -> None:
    assert getattr(_settings(timeouts={key: value}).timeouts, key) == value


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("failing_passes_reported_at", 0),
        ("failing_passes_reported_at", 1001),
        ("account_ending_chars", 0),
        ("account_ending_chars", 33),
    ],
)
def test_an_alerting_tunable_out_of_range_is_refused_by_its_key(key: str, value: int) -> None:
    assert f"alerts.{key}" in _problems(alerts={key: value})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("failing_passes_reported_at", 1),
        ("failing_passes_reported_at", 1000),
        ("account_ending_chars", 1),
        ("account_ending_chars", 32),
    ],
)
def test_an_alerting_tunable_at_its_bound_loads(key: str, value: int) -> None:
    assert getattr(_settings(alerts={key: value}).alerts, key) == value


def test_the_pass_and_the_loop_take_the_alerting_tunables_from_the_settings() -> None:
    settings = _settings(alerts={"failing_passes_reported_at": 5, "account_ending_chars": 7})
    assert serve_config(settings, notifiers=("email",)).failing_passes_reported_at == 5
    assert pass_config(settings, notifiers=("email",)).account_ending_chars == 7


@pytest.mark.parametrize(
    ("ntfy", "key"),
    [
        ({"urgent_priority": 6}, "urgent_priority"),
        ({"default_priority": 0}, "default_priority"),
        ({"urgent_tags": ["a,b"]}, "urgent_tags"),
        ({"default_tags": [""]}, "default_tags"),
        ({"urgent_tags": ["x"] * 6}, "urgent_tags"),
        ({"default_tags": ["x" * 65]}, "default_tags"),
    ],
)
def test_an_ntfy_priority_or_tag_ntfy_cannot_take_is_refused_by_its_key(ntfy: dict[str, Any], key: str) -> None:
    assert f"ntfy.{key}" in _problems(ntfy=ntfy)


def test_the_ntfy_priorities_and_tags_at_their_bounds_load() -> None:
    ntfy = {"urgent_priority": 5, "default_priority": 1, "urgent_tags": ["x" * 64] * 5, "default_tags": []}
    loaded = _settings(ntfy=ntfy).ntfy
    assert (loaded.urgent_priority, loaded.default_priority) == (5, 1)
    assert (loaded.urgent_tags, loaded.default_tags) == (("x" * 64,) * 5, ())


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("restart_sec_s", 0),
        ("restart_sec_s", 3601),
        ("stop_margin_s", 34),
        ("stop_margin_s", 601),
        ("command_timeout_s", 89),
        ("command_timeout_s", 3601),
    ],
)
def test_a_service_manager_setting_out_of_range_is_refused_by_its_key(key: str, value: int) -> None:
    assert f"service_manager.{key}" in _problems(service_manager={key: value})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("restart_sec_s", 1),
        ("restart_sec_s", 3600),
        ("stop_margin_s", 35),
        ("stop_margin_s", 600),
        ("command_timeout_s", 90),
        ("command_timeout_s", 3600),
    ],
)
def test_a_service_manager_setting_at_its_bound_loads(key: str, value: int) -> None:
    assert getattr(_settings(service_manager={key: value}).service_manager, key) == value


# --- intervals ---------------------------------------------------------------------------------


def test_the_lock_wait_follows_its_configured_margin() -> None:
    settings = _settings(intervals={"pass_deadline_s": 300, "lock_wait_margin_s": 45})
    assert serve_config(settings, notifiers=("email",)).lock_wait_s == 345


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stale_after_site_intervals", 1),
        ("stale_after_site_intervals", 1001),
        ("lock_wait_margin_s", 4),
        ("lock_wait_margin_s", 601),
    ],
)
def test_an_interval_tunable_out_of_range_is_refused_by_its_key(key: str, value: int) -> None:
    assert f"intervals.{key}" in _problems(intervals={key: value})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stale_after_site_intervals", 2),
        ("stale_after_site_intervals", 1000),
        ("lock_wait_margin_s", 5),
        ("lock_wait_margin_s", 600),
    ],
)
def test_an_interval_tunable_at_its_bound_loads(key: str, value: int) -> None:
    # The refusals above also pass for a key the model does not know: this pins that the key exists.
    assert getattr(_settings(intervals={key: value}).intervals, key) == value


def test_the_default_intervals_are_a_ten_minute_site_pass_and_a_daily_station_pass() -> None:
    intervals = WatchdogSettings().intervals
    assert (intervals.site_pass_s, intervals.station_pass_s) == (600, 86_400)
    assert intervals.pass_deadline_s < intervals.site_pass_s


@pytest.mark.parametrize(
    ("intervals", "said"),
    [
        ({"site_pass_s": 600, "pass_deadline_s": 600}, "pass_deadline_s"),
        ({"site_pass_s": 600, "station_pass_s": 300}, "station_pass_s"),
    ],
    ids=["deadline-not-inside-the-pass", "stations-more-often-than-the-site"],
)
def test_intervals_that_contradict_each_other_are_refused(intervals: dict[str, int], said: str) -> None:
    problems = _problems(intervals=intervals)
    assert "intervals" in problems
    assert said in problems


# --- alerts: site name and time zone -----------------------------------------------------------


def test_an_empty_time_zone_means_the_hosts_own() -> None:
    assert WatchdogSettings().alerts.zone() is None


def test_a_named_time_zone_is_the_iana_zone() -> None:
    assert _settings(alerts={"timezone": "Europe/Vienna"}).alerts.zone() == ZoneInfo("Europe/Vienna")


@pytest.mark.parametrize("zone", ["Mars/Olympus_Mons", "../../etc/passwd", "/etc/localtime"])
def test_a_time_zone_that_is_not_an_iana_name_is_refused(zone: str) -> None:
    problems = _problems(alerts={"timezone": zone})
    assert "alerts.timezone" in problems
    assert "IANA" in problems


def test_an_empty_site_name_is_this_hosts_name() -> None:
    assert WatchdogSettings().alerts.site_name() == socket.gethostname()
    assert _settings(alerts={"site": "  home  "}).alerts.site_name() == "home"


@pytest.mark.parametrize(
    "site",
    ["home\nFix: run this", "home\u2028Fix: run this", "home\u2029Fix: run this", "x" * 65],
    ids=["newline", "line-separator", "paragraph-separator", "too-long"],
)
def test_a_site_name_that_would_break_a_subject_line_is_refused(site: str) -> None:
    assert "alerts.site" in _problems(alerts={"site": site})


@pytest.mark.parametrize(
    "site",
    ["home\u202eemoh", "ho\u00adme", "\ufeffhome", "home\u200d"],
    ids=["bidi-override", "soft-hyphen", "byte-order-mark", "zero-width-joiner"],
)
def test_a_site_name_with_an_invisible_format_character_is_refused_and_says_so(site: str) -> None:
    """A format character would display the site as something it is not; the refusal names the
    kind of character, not only "control characters", which these are not."""
    problems = _problems(alerts={"site": site})

    assert "alerts.site" in problems
    assert "invisible formatting characters" in problems


@pytest.mark.parametrize("site", ["K\u00fcche", "\u5bb6", "home \U0001f3e0"], ids=["umlaut", "cjk", "emoji"])
def test_a_site_name_in_any_script_is_accepted(site: str) -> None:
    assert _settings(alerts={"site": site}).alerts.site_name() == site


# --- heartbeat ---------------------------------------------------------------------------------


def test_the_start_message_is_sent_on_an_error_only_by_default_and_there_is_no_dead_man_ping() -> None:
    settings = WatchdogSettings()
    assert settings.messages.email.start is MessageLevel.ON_ERROR
    assert settings.messages.ntfy.start is MessageLevel.ON_ERROR
    heartbeat = settings.heartbeat
    assert heartbeat.secret_url.get_secret_value() == ""


def test_the_dead_man_url_is_a_secret_and_must_be_http() -> None:
    url = "https://hc-ping.example/3f1c9a7e-token"
    settings = _settings(heartbeat={"secret_url": url})
    assert settings.heartbeat.secret_url.get_secret_value() == url
    assert "3f1c9a7e-token" not in repr(settings)
    assert "heartbeat.secret_url" in _problems(heartbeat={"secret_url": "ftp://hc.example/x"})


def test_config_shows_the_dead_man_url_redacted(
    cli_runner: CliRunner, tmp_path: Path, clear_config_cache: None, production_factory: Callable[[], AppServices]
) -> None:
    # The URL usually carries the monitoring service's token; `config` must not print it. Set
    # through a real .env layer, as an owner would, next to a threshold that must come through.
    env_file = tmp_path / ".env"
    env_file.write_text(
        "WATCHDOG__HEARTBEAT__SECRET_URL=https://hc-ping.example/3f1c9a7e-token\nWATCHDOG__THRESHOLDS__UNREACHABLE=24\n"
    )
    result = cli_runner.invoke(
        cli_mod.cli,
        ["--env-file", str(env_file), "config", "--format", "json", "--section", "watchdog"],
        obj=production_factory,
    )
    assert result.exit_code == 0
    assert "3f1c9a7e-token" not in result.stdout
    shown = pydantic_core.from_json(result.stdout)["watchdog"]
    assert shown["heartbeat"]["secret_url"] == REDACTED_PLACEHOLDER
    # A .env value arrives as text; the model is what makes it the threshold.
    assert Thresholds.model_validate(shown["thresholds"]).unreachable == 24


# --- state -------------------------------------------------------------------------------------


def test_a_relative_state_directory_is_refused() -> None:
    # It would depend on the working directory, which differs between serve and accept.
    assert "state.directory" in _problems(state={"directory": "state"})


# --- one loader for every command --------------------------------------------------------------


def test_a_bad_threshold_is_refused_by_check_with_its_key_in_the_envelope(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    config = Config({"watchdog": {**SERVICE, "thresholds": {"unreachable": 0}}}, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def services() -> AppServices:
        return dataclasses.replace(build_testing(site=home_site), get_config=get_config)

    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=services)
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 78
    assert envelope["error"]["kind"] == "config"
    assert "watchdog.thresholds.unreachable" in envelope["error"]["message"]


# --- review take-in: bounds, keys, secrets, time zones, the state directory ----------------------


@pytest.mark.parametrize("key", sorted(Thresholds.model_fields))
@pytest.mark.parametrize("value", [0, 1001])
def test_every_threshold_is_bounded(key: str, value: int) -> None:
    # A zero would pass the loader and crash the policy at serve time instead of exiting 78.
    assert f"thresholds.{key}" in _problems(thresholds={key: value})


@pytest.mark.parametrize(
    ("sections", "key"),
    [
        ({"intervals": {"pass_deadline_s": 29}}, "intervals.pass_deadline_s"),
        ({"intervals": {"station_pass_s": 604_801}}, "intervals.station_pass_s"),
        ({"alerts": {"confirm_hold_s": 3601}}, "alerts.confirm_hold_s"),
        ({"heartbeat": {"timeout_s": 0}}, "heartbeat.timeout_s"),
        ({"heartbeat": {"timeout_s": 61}}, "heartbeat.timeout_s"),
    ],
    ids=[
        "deadline-too-short",
        "stations-too-rare",
        "hold-too-long",
        "heartbeat-timeout-zero",
        "heartbeat-timeout-long",
    ],
)
def test_values_outside_their_range_are_refused_by_key(sections: dict[str, Any], key: str) -> None:
    assert key in _problems(**sections)


def test_stations_may_be_probed_as_often_as_the_site_is_read() -> None:
    intervals = _settings(intervals={"site_pass_s": 900, "station_pass_s": 900, "pass_deadline_s": 600}).intervals
    assert intervals.station_pass_s == intervals.site_pass_s


@pytest.mark.parametrize(
    ("intervals", "key"),
    [
        ({"site_pass_s": 600, "pass_deadline_s": 600}, "intervals.pass_deadline_s"),
        ({"site_pass_s": 600, "station_pass_s": 300}, "intervals.station_pass_s"),
    ],
    ids=["deadline", "stations"],
)
def test_an_interval_contradicting_another_is_named_by_its_own_key(
    cli_runner: CliRunner, home_site: FakeSite, intervals: dict[str, int], key: str
) -> None:
    envelope, code = _check_json(home_site, {**SERVICE, "intervals": intervals}, cli_runner)
    assert code == 78
    assert f"watchdog.{key}:" in envelope["error"]["message"]
    assert "Value error" not in envelope["error"]["message"]


def test_a_pass_deadline_that_one_slow_pass_can_outlast_is_refused() -> None:
    # A pass past its deadline ends the process (plan decision 8): a peer trickling inside its own
    # budget must give a finding, not a restart on every pass.
    problems = _problems(timeouts={"speaker_budget_s": 400})
    assert "intervals" in problems
    assert "pass_deadline_s" in problems


@pytest.mark.parametrize(("deadline_s", "refused"), [(195, True), (196, False)], ids=["195-refused", "196-accepted"])
def test_the_pass_deadline_must_outlast_five_slow_service_calls_a_speaker_and_a_stream(
    deadline_s: int, refused: bool
) -> None:
    # At the default budgets one slow pass is five service calls of 30 s (liveness, devices,
    # version, registry, then the stored presets of the speaker's address), a speaker read of 30 s
    # and a stream probe of 15 s: 195 s. A deadline of 195 s ends such a pass in exit 70.
    intervals = {"pass_deadline_s": deadline_s}
    if refused:
        assert f"pass_deadline_s ({deadline_s}) must be longer than one slow pass" in _problems(intervals=intervals)
    else:
        assert _settings(intervals=intervals).intervals.pass_deadline_s == deadline_s


HEARTBEAT_URL = {"secret_url": "https://hc.example/ping/x"}


@pytest.mark.parametrize(
    ("sections", "refused"),
    [
        ({"intervals": {"site_pass_s": 400, "pass_deadline_s": 330}}, True),
        ({"intervals": {"site_pass_s": 400, "pass_deadline_s": 329}}, False),
        ({"intervals": {"site_pass_s": 400, "pass_deadline_s": 320}, "heartbeat": HEARTBEAT_URL}, True),
        ({"intervals": {"site_pass_s": 400, "pass_deadline_s": 319}, "heartbeat": HEARTBEAT_URL}, False),
        ({"timeouts": {"email_budget_s": 290}}, True),
        ({"ntfy": {"timeout_s": 60}, "timeouts": {"email_budget_s": 239}}, False),
        ({"ntfy": {"timeout_s": 60}, "timeouts": {"email_budget_s": 240}}, True),
        ({"ntfy": {"timeout_s": 60}, "timeouts": {"email_budget_s": 229}, "heartbeat": {"timeout_s": 60}}, False),
        (
            {
                "ntfy": {"timeout_s": 60},
                "timeouts": {"email_budget_s": 229},
                "heartbeat": {**HEARTBEAT_URL, "timeout_s": 11},
            },
            True,
        ),
        (
            {
                "ntfy": {"timeout_s": 60},
                "timeouts": {"email_budget_s": 229},
                "heartbeat": {**HEARTBEAT_URL, "timeout_s": 10},
            },
            False,
        ),
    ],
    ids=[
        "deadline-plus-70-reaches-the-interval",
        "one-second-inside",
        "with-a-heartbeat-deadline-plus-80-reaches-it",
        "with-a-heartbeat-one-second-inside",
        "a-long-email-budget",
        "the-notifiers-at-the-edge",
        "the-notifiers-past-the-edge",
        "a-heartbeat-timeout-without-a-url-is-not-counted",
        "a-longer-heartbeat-past-the-edge",
        "the-heartbeat-at-the-edge",
    ],
)
def test_a_pass_with_a_message_must_end_inside_its_interval(sections: dict[str, Any], refused: bool) -> None:
    # serve gives a pass with a message the notifiers' budgets on top of its deadline (ntfy 10 s
    # and email 60 s by default), and, when a heartbeat URL is set, the GET its timeout (10 s by
    # default) after it: that, too, must end before the next pass is due. With no URL nothing is
    # pinged, so the timeout is not counted.
    if not refused:
        _settings(**sections)
        return
    problems = _problems(**sections)
    assert "timeouts.email_budget_s" in problems
    assert "intervals.site_pass_s" in problems
    assert ("heartbeat.timeout_s" in problems) is ("secret_url" in sections.get("heartbeat", {}))


def test_a_delivery_that_would_overrun_the_interval_is_exit_78_naming_its_keys(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    envelope, code = _check_json(home_site, {**SERVICE, "timeouts": {"email_budget_s": 290}}, cli_runner)
    assert code == 78
    message = envelope["error"]["message"]
    assert "intervals.pass_deadline_s (300) plus the notifiers' budgets (300 s" in message
    assert "Value error" not in message


@pytest.mark.parametrize(
    "zone",
    ["a" * 300, "Europe/" + "a" * 300, "Europe", "  "],
    ids=["name-too-long", "path-part-too-long", "a-directory", "blank-is-host"],
)
def test_a_zone_name_the_zone_database_chokes_on_is_refused_not_a_crash(zone: str) -> None:
    if not zone.strip():
        assert _settings(alerts={"timezone": zone}).alerts.zone() is None
        return
    assert "alerts.timezone" in _problems(alerts={"timezone": zone})


def test_a_named_zone_may_carry_surrounding_blanks() -> None:
    assert _settings(alerts={"timezone": "  Europe/Vienna "}).alerts.zone() == ZoneInfo("Europe/Vienna")


def test_a_zone_name_too_long_for_the_filesystem_is_exit_78_through_check(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    envelope, code = _check_json(home_site, {**SERVICE, "alerts": {"timezone": "a" * 300}}, cli_runner)
    assert code == 78
    assert "watchdog.alerts.timezone" in envelope["error"]["message"]


def test_a_settings_loader_that_crashes_is_an_internal_envelope_and_exit_2(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    # Any failure of loading that is not a refused value is "could not tell", never borrowing 1.
    def crash(_config: Mapping[str, Any]) -> WatchdogSettings:
        raise RuntimeError("boom")

    config = Config({"watchdog": SERVICE}, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def services() -> AppServices:
        return dataclasses.replace(build_testing(site=home_site), get_config=get_config, load_watchdog_settings=crash)

    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=services)
    assert result.exit_code == 2
    assert pydantic_core.from_json(result.stdout)["error"]["kind"] == "internal"


@pytest.mark.parametrize("site", [4711, 3.5], ids=["int", "float"])
def test_a_number_reaching_the_site_name_is_refused_not_rewritten(site: float) -> None:
    # The loader restores a .env/environment number to its digits (tests/test_config_text_fields.py);
    # one that still arrives here came from TOML or --set, whose text is gone.
    problems = _problems(alerts={"site": site})
    assert "alerts.site" in problems
    assert "write it quoted" in problems


@pytest.mark.parametrize(
    "url",
    ["http://\x01bad", "http://exa mple:8000", "http://127.0.0.1:99999", "https://", "ftp://192.0.2.10"],
    ids=["control-character", "space-in-host", "port-out-of-range", "no-host", "not-http"],
)
def test_a_service_url_that_is_not_a_usable_http_url_is_refused(url: str) -> None:
    assert "service_url" in _problems(service_url=url)


def test_a_heartbeat_url_with_no_host_is_refused_and_an_upper_case_scheme_is_fine() -> None:
    assert "heartbeat.secret_url" in _problems(heartbeat={"secret_url": "https://"})
    assert (
        _settings(heartbeat={"secret_url": " HTTPS://hc.example/x "}).heartbeat.secret_url.get_secret_value()
        == "HTTPS://hc.example/x"
    )


@pytest.mark.parametrize(
    "sections",
    [{"heartbeat": {"secret_url": "hxxps://hc-ping.io/SECRET-TOKEN"}}, {"admin": {"password": ["SECRET-TOKEN"]}}],
    ids=["heartbeat", "admin"],
)
def test_a_refused_secret_never_appears_in_the_error(sections: dict[str, Any]) -> None:
    assert "SECRET-TOKEN" not in _problems(**sections)


def test_a_configured_state_directory_is_used_whatever_the_environment_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # serve (under systemd) and accept (from a shell) must resolve the same file, so nothing in the
    # process environment moves it; install-service writes the directory into the config.
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "elsewhere"))
    assert state_file(_settings(state={"directory": f"  {tmp_path}  "}).state) == tmp_path / "state.json"
    assert (
        state_file(WatchdogSettings().state)
        == platformdirs.user_state_path("soundtouch-watchdog", appauthor=False) / "state.json"
    )


def _check_json(site: FakeSite, watchdog: dict[str, Any], cli_runner: CliRunner) -> tuple[dict[str, Any], int]:
    config = Config({"watchdog": watchdog}, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def services() -> AppServices:
        return dataclasses.replace(build_testing(site=site), get_config=get_config)

    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=services)
    return pydantic_core.from_json(result.stdout), result.exit_code
