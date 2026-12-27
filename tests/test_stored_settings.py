"""The configuration with stored changes applied, and the one way every caller changes a setting."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from soundtouch_watchdog.adapters.config.stored_settings import (
    configured_values,
    live_settings,
    run_settings,
    unheard_repairs,
    with_changes,
)
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore, SettingsFile
from soundtouch_watchdog.application.change_settings import SettingChangedError, change_setting, setting_states
from soundtouch_watchdog.application.settings_store import StoredSettings
from soundtouch_watchdog.domain.changeable import (
    CHANGEABLE,
    SettingType,
    UnknownSettingError,
    ValueRefusedError,
    checked_value,
)
from soundtouch_watchdog.domain.findings import FindingKind

if TYPE_CHECKING:
    from pathlib import Path

START = "messages.email.start"
CONFIGURED = configured_values(load_watchdog_settings({}))


def _loaded(setting_id: str, value: object) -> dict[str, Any]:
    tree: Any = value
    for key in reversed(("watchdog", *setting_id.split("."))):
        tree = {key: tree}
    return tree


def _samples(setting_id: str) -> list[object]:
    setting = CHANGEABLE[setting_id]
    if setting.type is SettingType.TIME_OF_DAY:
        return ["00:00", "23:59"]
    return [[], [setting.allowed[0]]] if setting.type is SettingType.FINDING_KINDS else list(setting.allowed)


def _repairing(**changes: Any) -> dict[str, Any]:
    repair: dict[str, Any] = {
        "enabled": True,
        "dry_run": True,
        "repair_budget_s": 400,
        "kinds": ["clock-reset", "account-short", "short", "wedged"],
        "speaker_service_url": "http://192.0.2.10:8000",
    }
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "intervals": {"site_pass_s": 3600, "pass_deadline_s": 900},
            "repair": repair | changes,
        }
    }


def _file(tmp_path: Path) -> SettingsFile:
    state = tmp_path / "state.json"
    store = FileStateStore(state, clock=FixedClock(1), create=True)
    with store.lock():
        store.load()
    return SettingsFile(state, clock=FixedClock(1))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("setting_id", CHANGEABLE)
def test_a_stored_change_gives_the_settings_the_same_line_in_a_file_gives(setting_id: str) -> None:
    for value in _samples(setting_id):
        changed = with_changes(load_watchdog_settings({}), {setting_id: checked_value(setting_id, value)})
        assert changed == load_watchdog_settings(_loaded(setting_id, value))
        assert repr(changed) == repr(load_watchdog_settings(_loaded(setting_id, value)))
        assert configured_values(changed) == {**CONFIGURED, setting_id: checked_value(setting_id, value)}


@pytest.mark.os_agnostic
def test_the_configured_values_are_plain_words() -> None:
    assert set(CONFIGURED) == set(CHANGEABLE)
    assert {type(value) for value in CONFIGURED.values()} == {str, tuple}
    assert CONFIGURED["messages.ntfy.wifi_report"] == "never"
    muted = configured_values(load_watchdog_settings(_loaded("messages.email.muted_kinds", ["wedged"])))
    assert [type(kind) for kind in muted["messages.email.muted_kinds"]] == [str]


@pytest.mark.os_agnostic
def test_a_repair_nobody_would_hear_of_pauses_and_the_others_go_on() -> None:
    settings = load_watchdog_settings(_repairing(), resolve=lambda _host: ())
    assert live_settings(settings, {}, notifiers=("email",)).settings == settings

    live = live_settings(settings, {"messages.email.muted_kinds": ("short",)}, notifiers=("email",))
    assert live.paused_repairs == (FindingKind.SHORT,)
    assert live.settings.repair.kinds == (FindingKind.CLOCK_RESET, FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED)


@pytest.mark.os_agnostic
def test_the_short_repair_pauses_with_the_account_repair_it_needs() -> None:
    settings = load_watchdog_settings(_repairing(), resolve=lambda _host: ())
    live = live_settings(settings, {"messages.email.muted_kinds": ("account-short",)}, notifiers=("email",))
    assert live.paused_repairs == (FindingKind.ACCOUNT_SHORT, FindingKind.SHORT)
    assert live.settings.repair.kinds == (FindingKind.CLOCK_RESET, FindingKind.WEDGED)
    told = run_settings(settings, {"messages.email.muted_kinds": ("account-short",)}, notifiers=("email",))
    assert told.paused_repairs == live.paused_repairs
    assert [kind for kind, _mode in live.settings.repair.repair_modes] == [FindingKind.CLOCK_RESET, FindingKind.WEDGED]

    accounts = ["clock-reset", "account-short"]
    alone = load_watchdog_settings(_repairing(kinds=accounts), resolve=lambda _host: ())
    live = live_settings(alone, {"messages.email.muted_kinds": ("account-short",)}, notifiers=("email",))
    assert live.paused_repairs == (FindingKind.ACCOUNT_SHORT,)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("part", ["alerts", "repairs"])
def test_the_alert_and_the_repair_reports_must_reach_one_notifier(part: str) -> None:
    settings = load_watchdog_settings(_repairing(), resolve=lambda _host: ())
    all_three = (FindingKind.ACCOUNT_SHORT, FindingKind.SHORT, FindingKind.WEDGED)
    off = {f"messages.email.{part}": "never"}

    live = live_settings(settings, off, notifiers=("email",))
    assert live.paused_repairs == all_three
    assert live.settings.repair.kinds == (FindingKind.CLOCK_RESET,)
    assert live_settings(settings, off, notifiers=("email", "ntfy")).paused_repairs == ()

    other = "repairs" if part == "alerts" else "alerts"
    split = with_changes(settings, {**off, f"messages.ntfy.{other}": "never"})
    assert unheard_repairs(split, notifiers=("email", "ntfy")) == all_three


@pytest.mark.os_agnostic
def test_a_repair_that_is_off_does_not_pause() -> None:
    settings = load_watchdog_settings(_repairing(enabled=False), resolve=lambda _host: ())
    live = live_settings(settings, {"messages.email.alerts": "never"}, notifiers=("email",))
    assert live.paused_repairs == ()
    assert live.settings.repair == settings.repair


@pytest.mark.os_agnostic
def test_each_setting_says_what_holds_what_is_configured_and_whether_it_was_changed() -> None:
    states = {
        each.setting_id: each
        for each in setting_states(
            CONFIGURED, CONFIGURED, StoredSettings(values={START: "never", "messages.updates": "on_error"})
        )
    }
    assert tuple(states) == tuple(CHANGEABLE)
    start, updates, report = states[START], states["messages.updates"], states["wifi.report_at"]
    assert (start.value, start.configured, start.changed) == ("never", "on_error", True)
    assert (updates.value, updates.configured, updates.changed) == ("on_error", "on_error", True)
    assert (report.value, report.configured, report.changed) == ("07:00", "07:00", False)


@pytest.mark.os_agnostic
def test_a_change_with_an_outdated_view_is_refused_and_says_what_holds(tmp_path: Path) -> None:
    file = _file(tmp_path)
    change_setting(file, configured=CONFIGURED, setting_id=START, value="always", expected="on_error")
    with pytest.raises(SettingChangedError) as refused:
        change_setting(file, configured=CONFIGURED, setting_id=START, value="never", expected="on_error")
    assert refused.value.value == "always"
    with pytest.raises(SettingChangedError):
        change_setting(file, configured=CONFIGURED, setting_id=START, value=None, expected="on_error")
    assert dict(file.read().values) == {START: "always"}


@pytest.mark.os_agnostic
def test_the_same_change_asked_twice_succeeds_twice(tmp_path: Path) -> None:
    file = _file(tmp_path)
    for _ in range(2):
        stored = change_setting(file, configured=CONFIGURED, setting_id=START, value="never", expected="on_error")
        assert dict(stored.values) == {START: "never"}
    for _ in range(2):
        stored = change_setting(file, configured=CONFIGURED, setting_id=START, value=None, expected="never")
        assert dict(stored.values) == {}


@pytest.mark.os_agnostic
def test_setting_the_configured_value_pins_it(tmp_path: Path) -> None:
    stored = change_setting(_file(tmp_path), configured=CONFIGURED, setting_id=START, value="on_error")
    assert dict(stored.values) == {START: "on_error"}


@pytest.mark.os_agnostic
def test_a_nonsense_expectation_or_id_is_refused(tmp_path: Path) -> None:
    file = _file(tmp_path)
    with pytest.raises(ValueRefusedError):
        change_setting(file, configured=CONFIGURED, setting_id=START, value="never", expected="weekly")
    with pytest.raises(UnknownSettingError):
        change_setting(file, configured=CONFIGURED, setting_id="messages.email", value=None)
    assert dict(file.read().values) == {}
