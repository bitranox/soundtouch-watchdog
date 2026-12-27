"""``settings list``, ``set`` and ``reset``, run end to end over a real settings file."""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Any

import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, state_file
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore, SettingsFile
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.changeable import CHANGEABLE
from soundtouch_watchdog.domain.errors import SettingsNotStoredError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner, Result

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.change_settings import SettingsDesk

pytestmark = pytest.mark.os_linux

NOW = 1_796_400_000
START = "messages.email.start"
MUTED = "messages.email.muted_kinds"
REPORT_AT = "wifi.report_at"


@dataclasses.dataclass
class Host:
    """The state directory of one installation, and the command line on it."""

    runner: CliRunner
    data: dict[str, Any]

    @property
    def store(self) -> FileStateStore:
        return FileStateStore(state_file(load_watchdog_settings(self.data).state), clock=FixedClock(NOW), create=True)

    @property
    def file(self) -> SettingsFile:
        return SettingsFile(self.store.path, clock=FixedClock(NOW))

    def services(self) -> AppServices:
        config = Config(self.data, {})

        def get_config(**_kwargs: Any) -> Config:
            return config

        return dataclasses.replace(build_testing(now=NOW), get_config=get_config)

    def run(self, *args: str, services: Callable[[], AppServices] | None = None) -> Result:
        return self.runner.invoke(cli_mod.cli, ["settings", *args], obj=services or self.services)

    def told(self, *args: str) -> dict[str, Any]:
        result = self.run(*args, "--json")
        assert result.exit_code == 0, result.output
        envelope = json.loads(result.stdout)
        assert (envelope["ok"], envelope["command"], envelope["skipped"]) == (True, f"settings {args[0]}", [])
        return envelope["data"]

    def listed(self) -> dict[str, dict[str, Any]]:
        return {each["id"]: each for each in self.told("list")["settings"]}


@pytest.fixture
def host(cli_runner: CliRunner, tmp_path: Path) -> Host:
    made = Host(
        runner=cli_runner,
        data={
            "watchdog": {
                "service_url": "http://192.0.2.10:8000",
                "state": {"directory": str(tmp_path / "state")},
                "messages": {"email": {"start": "always"}},
            }
        },
    )
    store = made.store
    with store.lock():
        store.save(store.load())
    return made


def test_the_list_holds_every_setting_that_can_be_changed_and_where_its_value_is_from(host: Host) -> None:
    host.file.change(REPORT_AT, "06:30")
    listed = host.listed()
    assert list(listed) == list(CHANGEABLE)
    assert listed[START] == {
        "id": START,
        "type": "level",
        "allowed": ["always", "on_error", "never"],
        "value": "always",
        "configured": "always",
        "default": "on_error",
        "source": "configuration",
    }
    changed = listed[REPORT_AT]
    assert (changed["value"], changed["configured"], changed["source"]) == ("06:30", "07:00", "changed")
    assert (changed["type"], changed["allowed"]) == ("time_of_day", None)


def test_the_list_for_a_person_names_what_was_changed(host: Host) -> None:
    host.file.change(START, "never")
    lines = host.run("list").stdout.splitlines()
    assert len(lines) == len(CHANGEABLE)
    assert f"{START} = never (changed; the configuration says always)" in lines
    assert f'{MUTED} = ""' in lines
    assert f"{REPORT_AT} = 07:00 (this host's own time zone)" in lines


def test_the_time_of_day_is_told_with_the_zone_it_is_meant_in(host: Host) -> None:
    assert host.told("list")["time_zone"] is None
    host.data["watchdog"]["alerts"] = {"timezone": "Europe/Vienna"}
    assert host.told("list")["time_zone"] == "Europe/Vienna"
    assert f"{REPORT_AT} = 07:00 (Europe/Vienna)" in host.run("list").stdout.splitlines()

    changed = host.run("set", REPORT_AT, "06:30").stdout.splitlines()[0]
    assert changed == f"{REPORT_AT} = 06:30 (Europe/Vienna) (changed; the configuration says 07:00)"
    assert host.told("reset", REPORT_AT)["time_zone"] == "Europe/Vienna"


def test_a_change_is_stored_and_told_and_a_reset_gives_the_configured_value_back(host: Host) -> None:
    changed = host.told("set", START, "never")
    assert changed["holds_from"] == "next_pass"
    assert (changed["setting"]["value"], changed["setting"]["source"]) == ("never", "changed")
    assert host.file.read().values == {START: "never"}
    back = host.told("reset", START)
    assert (back["setting"]["value"], back["setting"]["source"]) == ("always", "configuration")
    assert host.file.read().values == {}


def test_a_change_says_when_it_holds(host: Host) -> None:
    result = host.run("set", START, "never")
    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        f"{START} = never (changed; the configuration says always)",
        "holds from the next pass of serve",
    ]


@pytest.mark.parametrize(
    ("typed", "kinds"),
    [("wedged", ("wedged",)), ("short, wedged", ("short", "wedged")), ("", ()), ("  ", ())],
)
def test_finding_kinds_are_typed_as_a_list_with_commas(host: Host, typed: str, kinds: tuple[str, ...]) -> None:
    assert set(host.told("set", MUTED, typed)["setting"]["value"]) == set(kinds)
    assert set(host.file.read().values[MUTED]) == set(kinds)


@pytest.mark.parametrize(
    ("setting_id", "value", "why"),
    [
        (START, "sometimes", "VALUE must be one of always, on_error, never"),
        (MUTED, "wedged,", "VALUE must be a list of kinds that alert"),
        (REPORT_AT, "25:00", 'VALUE must be a time of day as "HH:MM"'),
    ],
)
def test_a_value_the_setting_does_not_accept_changes_nothing(host: Host, setting_id: str, value: str, why: str) -> None:
    result = host.run("set", setting_id, value, "--json")
    assert result.exit_code == 2
    told = json.loads(result.stdout)
    assert (told["ok"], told["error"]["kind"]) == (False, "usage")
    assert why in told["error"]["message"]
    assert host.file.read().values == {}


@pytest.mark.parametrize("args", [("set", "admin.password", "x"), ("reset", "repair.enabled"), ("set", "nothing", "x")])
def test_only_a_setting_of_the_list_can_be_named(host: Host, args: tuple[str, ...]) -> None:
    assert host.run(*args).exit_code == 2
    assert host.file.read().values == {}


def test_the_switch_for_the_socket_does_not_bind_the_owner_at_the_keyboard(host: Host) -> None:
    host.data["watchdog"]["api"] = {"change_settings": False}
    assert host.told("set", START, "never")["setting"]["value"] == "never"


def test_a_change_that_cannot_be_stored_says_why(host: Host) -> None:
    def full(settings: WatchdogSettings) -> SettingsDesk:
        desk = host.services().open_settings(settings)

        class Full(SettingsFile):
            def change(self, *_args: object, **_kwargs: object) -> Any:
                raise SettingsNotStoredError("no space left on device")

        return dataclasses.replace(desk, store=Full(host.store.path, clock=FixedClock(NOW)))

    result = host.run(
        "set", START, "never", "--json", services=lambda: dataclasses.replace(host.services(), open_settings=full)
    )
    assert result.exit_code == 2
    error = json.loads(result.stdout)["error"]
    assert (error["kind"], error["message"]) == ("store", "the setting was not stored: no space left on device")


def test_a_file_of_a_newer_version_is_told_and_not_changed(host: Host) -> None:
    path = host.store.path.with_name("settings.json")
    path.write_text('{"format": 99, "settings": {}}', encoding="utf-8")
    before = path.read_bytes()
    assert host.told("list")["problem"] == "newer"
    assert "a newer version wrote the settings file" in host.run("list").stderr
    result = host.run("set", START, "never")
    assert result.exit_code == 2
    assert "nothing can be changed: a newer version of the watchdog wrote the settings file" in result.stderr
    assert "not stored" not in result.stderr
    assert path.read_bytes() == before


def test_a_damaged_file_is_told_and_the_next_change_replaces_it(host: Host) -> None:
    host.store.path.with_name("settings.json").write_text("{", encoding="utf-8")
    assert host.told("list")["problem"] == "damaged"
    assert "the settings file is damaged" in host.run("list").stderr
    assert host.told("set", START, "never")["setting"]["value"] == "never"
    assert host.told("list")["problem"] is None


@pytest.mark.parametrize("args", [("list",), ("set", START, "never"), ("reset", START)])
def test_without_a_state_file_nothing_is_made(host: Host, args: tuple[str, ...]) -> None:
    host.store.path.unlink()
    result = host.run(*args)
    assert result.exit_code == 78
    assert "no state file" in result.stderr
    assert not host.store.path.with_name("settings.json").exists()


@pytest.mark.parametrize("args", [("list",), ("set", START, "never"), ("reset", START)])
def test_a_failure_of_the_command_itself_is_a_crash_with_exit_2(host: Host, args: tuple[str, ...]) -> None:
    def broken(_settings: WatchdogSettings) -> SettingsDesk:
        raise RuntimeError("no room")

    services = dataclasses.replace(host.services(), open_settings=broken)
    result = host.run(*args, "--json", services=lambda: services)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["kind"] == "internal"


def _with_a_named_service(host: Host, addresses: tuple[str, ...] | None) -> Callable[[], AppServices]:
    """Repair on, its service URL by a name that resolves to ``addresses``; ``None``: the resolver cannot say now."""
    host.data["watchdog"] |= {
        "intervals": {"site_pass_s": 3600, "pass_deadline_s": 900},
        "repair": {
            "enabled": True,
            "repair_budget_s": 400,
            "kinds": ["account-short"],
            "speaker_service_url": "http://aftertouch.lan:8000",
        },
    }
    config = Config(host.data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    lookups = {"aftertouch.lan": addresses}
    return lambda: dataclasses.replace(build_testing(now=NOW, host_addresses=lookups), get_config=get_config)


@pytest.mark.parametrize(
    ("args", "stored"),
    [
        (("list",), {REPORT_AT: "06:30"}),
        (("set", START, "never"), {REPORT_AT: "06:30", START: "never"}),
        (("reset", REPORT_AT), {}),
    ],
    ids=["list", "set", "reset"],
)
def test_a_lookup_that_could_not_answer_does_not_stop_a_settings_command(
    host: Host, args: tuple[str, ...], stored: dict[str, str]
) -> None:
    """The commands use files of this host alone, so a DNS outage must not keep a mail from being silenced."""
    file = host.file
    file.change(REPORT_AT, "06:30")
    result = host.run(*args, services=_with_a_named_service(host, None))
    assert (result.exit_code, result.stderr) == (0, "")
    assert file.read().values == stored


def test_a_name_that_does_not_exist_still_stops_a_settings_command(host: Host) -> None:
    result = host.run("list", services=_with_a_named_service(host, ()))
    assert result.exit_code == 78
    assert "aftertouch.lan does not resolve on this host" in result.stderr


def test_a_missing_state_file_is_the_one_problem_told_while_a_lookup_could_not_answer(host: Host) -> None:
    host.store.path.unlink()
    result = host.run("list", services=_with_a_named_service(host, None))
    assert result.exit_code == 78
    assert "state file" in result.stderr
    assert "aftertouch.lan" not in result.stderr
