"""The settings over the status socket: what is told, what a caller may change, and what it may not."""

from __future__ import annotations

import errno
import json
import logging
import os
import socket
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

import pytest
from api_world import answers
from message_levels import every_message
from pydantic import SecretStr

from soundtouch_watchdog.adapters.api import Answers, SettingsAnswers
from soundtouch_watchdog.adapters.config.api_settings import ApiSettings
from soundtouch_watchdog.adapters.config.shown_settings import settings_desk
from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    NtfySettings,
    StateSettings,
    WatchdogSettings,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore, SettingsFile, StoreSeams
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.changeable import CHANGEABLE

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from soundtouch_watchdog.adapters.memory.site import FakeSite

NOW = 1_790_519_120
START = "messages.email.start"
MUTED = "messages.ntfy.muted_kinds"
REPORT_AT = "wifi.report_at"
SECRET_WORD = "tk-0123456789"
TOPIC = "house-of-examples"
CONFIGURED = WatchdogSettings(
    service_url="http://192.0.2.10:8000",
    alerts=AlertSettings(timezone="Europe/Vienna"),
    messages=every_message(),
    ntfy=NtfySettings(topic=TOPIC, token=SecretStr(SECRET_WORD)),
)


def _full_disk(_handle: int) -> None:
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


class Site:
    """A site whose serve has run once, asked over its socket's answers."""

    def __init__(self, directory: Path) -> None:
        self.state = directory / "state.json"
        self.path = directory / "settings.json"
        store = FileStateStore(self.state, clock=FixedClock(NOW), create=True)
        with store.lock():
            store.load()

    def file(self, *, seams: StoreSeams | None = None) -> SettingsFile:
        return SettingsFile(self.state, clock=FixedClock(NOW), seams=seams, lock_wait_s=0.05)

    def answers(self, *, may_change: bool = True, seams: StoreSeams | None = None) -> Answers:
        desk = settings_desk(CONFIGURED, store=self.file(seams=seams))
        return answers(settings=SettingsAnswers(desk=desk, may_change=may_change, notifiers=("ntfy",)))

    def ask(self, command: str, *, world: Answers | None = None, **asked: object) -> dict[str, Any]:
        line = json.dumps({"version": 1, "command": command, **asked}).encode() + b"\n"
        return json.loads((world or self.answers()).answer(line))

    def refused(self, command: str, *, world: Answers | None = None, **asked: object) -> tuple[str, str | None]:
        """The refusal, once it is sure that nothing was stored by it."""
        before = self.path.read_bytes() if self.path.exists() else None
        told = self.ask(command, world=world, **asked)
        assert told["ok"] is False
        assert (self.path.read_bytes() if self.path.exists() else None) == before
        return told["error"]["code"], told["error"]["field"]

    def listed(self, *, world: Answers | None = None) -> dict[str, dict[str, Any]]:
        return {each["id"]: each for each in self.ask("settings", world=world)["data"]["settings"]}


@pytest.fixture
def site(tmp_path: Path) -> Site:
    return Site(tmp_path)


def test_every_setting_that_can_be_changed_is_told_with_what_it_accepts(site: Site) -> None:
    told = site.ask("settings")["data"]
    assert {key: value for key, value in told.items() if key != "settings"} == {
        "changeable": True,
        "why_fixed": None,
        "problem": None,
        "holds_from": "next_pass",
        "time_zone": "Europe/Vienna",
        "notifiers": ["ntfy"],
    }
    changeable = [each["id"] for each in told["settings"] if each["changeable"]]
    assert changeable == list(CHANGEABLE)
    assert site.listed()[START] == {
        "id": START,
        "type": "level",
        "allowed": ["always", "on_error", "never"],
        "value": "always",
        "configured": "always",
        "default": "on_error",
        "source": "configuration",
        "changeable": True,
        "why_fixed": None,
    }
    assert site.listed()[REPORT_AT]["allowed"] is None


def test_a_setting_only_the_files_set_is_shown_and_says_so(site: Site) -> None:
    listed = site.listed()
    assert listed["repair.enabled"] == {
        "id": "repair.enabled",
        "type": "boolean",
        "allowed": None,
        "value": False,
        "configured": False,
        "default": False,
        "source": "configuration",
        "changeable": False,
        "why_fixed": "file_only",
    }
    assert listed["repair.kinds"]["value"] == ["account_short"]
    assert (listed["intervals.site_pass_s"]["type"], listed["intervals.site_pass_s"]["value"]) == ("integer", 600)


def test_of_a_secret_only_its_presence_is_told_and_no_address_or_topic(site: Site) -> None:
    listed = site.listed()
    assert (listed["ntfy.token"]["type"], listed["ntfy.token"]["value"], listed["ntfy.token"]["default"]) == (
        "secret",
        True,
        False,
    )
    assert listed["admin.password"]["value"] is False
    told = json.dumps(site.ask("settings"))
    assert not [each for each in (SECRET_WORD, TOPIC, "192.0.2.10") if each in told]


def test_an_empty_time_zone_is_null(site: Site) -> None:
    desk = settings_desk(WatchdogSettings(), store=site.file())
    world = answers(settings=SettingsAnswers(desk=desk, may_change=True, notifiers=()))
    assert site.ask("settings", world=world)["data"]["time_zone"] is None


@pytest.mark.parametrize(
    ("setting_id", "value", "stored"),
    [
        (START, "never", "never"),
        (REPORT_AT, "06:30", "06:30"),
        (MUTED, ["station_dead", "account_short"], ["account-short", "station-dead"]),
        (MUTED, [], []),
    ],
)
def test_a_change_is_stored_and_answered_with_the_setting_as_it_stands(
    site: Site, setting_id: str, value: object, stored: object
) -> None:
    told = site.ask("set_setting", id=setting_id, value=value)["data"]
    assert told["holds_from"] == "next_pass"
    assert told["setting"]["source"] == "changed"
    assert told["setting"] == site.listed()[setting_id]
    held = site.file().read().values[setting_id]
    assert (list(held) if isinstance(held, tuple) else held) == stored


def test_the_kinds_an_answer_gives_can_be_sent_back_as_they_are(site: Site) -> None:
    allowed = site.listed()[MUTED]["allowed"]
    assert all("-" not in each for each in allowed)
    assert site.ask("set_setting", id=MUTED, value=allowed)["data"]["setting"]["value"] == allowed


def test_the_kinds_the_files_mute_are_told_in_the_spelling_of_the_protocol(site: Site) -> None:
    muted = every_message({"ntfy": {"muted_kinds": ["notifier-failing"]}})
    desk = settings_desk(CONFIGURED.model_copy(update={"messages": muted}), store=site.file())
    told = site.listed(world=answers(settings=SettingsAnswers(desk=desk, may_change=True, notifiers=("ntfy",))))[MUTED]
    assert (told["value"], told["configured"]) == (["notifier_failing"], ["notifier_failing"])


def test_a_reset_brings_the_configured_value_back(site: Site) -> None:
    site.ask("set_setting", id=START, value="never")
    told = site.ask("reset_setting", id=START)["data"]["setting"]
    assert (told["value"], told["source"]) == ("always", "configuration")
    assert START not in site.file().read().values


@pytest.mark.parametrize(
    "asked",
    [
        {"command": "set_setting", "id": START, "value": "never", "expected": "always"},
        {"command": "reset_setting", "id": START, "expected": "never"},
    ],
)
def test_the_same_request_twice_succeeds_twice(site: Site, asked: Mapping[str, Any]) -> None:
    if asked["command"] == "reset_setting":
        site.ask("set_setting", id=START, value="never")
    first, second = site.ask(**asked), site.ask(**asked)
    assert first["ok"] is True
    assert first == second


def test_a_setting_somebody_else_changed_meanwhile_stays_as_they_left_it(site: Site) -> None:
    site.ask("set_setting", id=START, value="never")
    assert site.refused("set_setting", id=START, value="on_error", expected="always") == ("changed", "expected")
    assert site.refused("reset_setting", id=START, expected="always") == ("changed", "expected")
    assert site.ask("set_setting", id=START, value="on_error", expected="never")["ok"] is True


def test_an_outdated_view_of_a_setting_nobody_changed_is_refused(site: Site) -> None:
    assert site.refused("set_setting", id=START, value="never", expected="on_error") == ("changed", "expected")
    assert site.ask("set_setting", id=START, value="never", expected="always")["ok"] is True


def test_the_expected_kinds_are_compared_in_the_spelling_they_are_told_in(site: Site) -> None:
    site.ask("set_setting", id=MUTED, value=["station_dead"])
    assert site.refused("set_setting", id=MUTED, value=[], expected=["short"]) == ("changed", "expected")
    assert site.ask("set_setting", id=MUTED, value=[], expected=["station_dead"])["ok"] is True


@pytest.mark.parametrize(
    ("asked", "field"),
    [
        ({"id": START, "value": "sometimes"}, "value"),
        ({"id": START, "value": None}, "value"),
        ({"id": START}, "value"),
        ({"id": START, "value": True}, "value"),
        ({"id": START, "value": ["never"]}, "value"),
        ({"id": START, "value": "never", "expected": "sometimes"}, "expected"),
        ({"id": START, "value": "never", "expected": 1}, "expected"),
        ({"id": REPORT_AT, "value": "24:00"}, "value"),
        ({"id": MUTED, "value": ["account_short", "account-short"]}, "value"),
        ({"id": MUTED, "value": ["unregistered"]}, "value"),
        ({"id": MUTED, "value": "short"}, "value"),
        ({"id": "messages.email.nothing", "value": "never"}, "id"),
        ({"id": 7, "value": "never"}, "id"),
        ({"value": "never"}, "id"),
    ],
)
def test_a_wrong_part_of_a_change_is_named_and_nothing_is_stored(
    site: Site, asked: Mapping[str, Any], field: str
) -> None:
    assert site.refused("set_setting", **asked) == ("bad_value", field)


@pytest.mark.parametrize(
    ("command", "field"),
    [
        ("set_setting", "id"),
        ("set_setting", "value"),
        ("set_setting", "expected"),
        ("reset_setting", "id"),
        ("reset_setting", "expected"),
    ],
)
@pytest.mark.parametrize(
    "odd",
    [
        "x" * 3000,
        "\x00\n\x1b[31m",
        [["never"]],
        [None],
        ["never"] * 200,
        {"id": START},
        1e308,
        -1,
        True,
    ],
    ids=["long", "control", "nested", "null_in_list", "many", "object", "huge", "negative", "true"],
)
def test_an_odd_value_is_refused_as_a_wrong_field_and_never_as_a_fault(
    site: Site, command: str, field: str, odd: object
) -> None:
    sound: dict[str, object] = {"id": START} if command == "reset_setting" else {"id": START, "value": "never"}
    assert site.refused(command, world=None, **{**sound, field: odd}) == ("bad_value", field)


@pytest.mark.parametrize("command", ["set_setting", "reset_setting"])
@pytest.mark.parametrize(
    ("more", "field"),
    [
        ({"expected": None}, "expected"),
        ({"expectd": "always"}, "expectd"),
        ({"x-y": 1}, None),
        ({"x" * 40: 1}, "x" * 40),
        ({"x" * 41: 1}, None),
        ({"x" * 3000: 1}, None),
        ({"a\nb": 1}, None),
    ],
    ids=["null", "misspelt", "odd", "40-letters", "41-letters", "long", "control"],
)
def test_a_change_that_may_mean_something_else_is_refused(
    site: Site, command: str, more: dict[str, object], field: str | None
) -> None:
    sound: dict[str, object] = {"id": START} if command == "reset_setting" else {"id": START, "value": "never"}
    assert site.refused(command, world=None, **sound, **more) == ("bad_value", field)
    assert site.ask(command, world=None, **sound)["ok"] is True


def test_a_reset_takes_no_value(site: Site) -> None:
    assert site.refused("reset_setting", id=START, value="never") == ("bad_value", "value")


@pytest.mark.parametrize("command", ["status", "settings"])
def test_a_question_with_a_field_too_many_is_answered(site: Site, command: str) -> None:
    told = site.ask(command, more=1)
    assert told["ok"] is True or told["error"]["code"] == "not_ready"


@pytest.mark.parametrize("command", ["set_setting", "reset_setting"])
def test_half_a_character_makes_the_whole_line_no_json(site: Site, command: str) -> None:
    assert site.refused(command, id=chr(0xD800), value="never") == ("bad_value", None)


def test_a_setting_only_the_files_set_cannot_be_changed(site: Site) -> None:
    assert site.refused("set_setting", id="repair.enabled", value="true") == ("not_changeable", "id")
    assert site.refused("reset_setting", id="ntfy.token") == ("not_changeable", "id")


#: One value of every JSON type; no request may be judged by it before its id is.
EVERY_TYPE = [True, 7, 1.5, None, "true", ["never"], [["never"]], {"a": 1}]


@pytest.mark.parametrize("sent", EVERY_TYPE, ids=repr)
@pytest.mark.parametrize(
    ("setting_id", "code"),
    [
        ("repair.enabled", "not_changeable"),
        ("intervals.site_pass_s", "not_changeable"),
        ("messages.email.nothing", "bad_value"),
    ],
)
def test_the_id_is_judged_before_the_value_whatever_type_that_has(
    site: Site, setting_id: str, code: str, sent: object
) -> None:
    assert site.refused("set_setting", id=setting_id, value=sent) == (code, "id")
    assert site.refused("set_setting", id=setting_id, value="never", expected=sent) == (code, "id")
    assert site.refused("reset_setting", id=setting_id, expected=sent) == (code, "id")


@pytest.mark.parametrize("sent", [True, None, {"a": 1}], ids=repr)
def test_where_nothing_can_be_changed_that_is_the_answer_whatever_was_sent(site: Site, sent: object) -> None:
    world = site.answers(may_change=False)
    assert site.refused("set_setting", world=world, id="repair.enabled", value=sent) == ("not_changeable", None)
    assert site.refused("set_setting", world=world, id=START, value=sent) == ("not_changeable", None)


def test_where_the_owner_switched_changing_off_everything_is_shown_and_nothing_changes(site: Site) -> None:
    site.file().change(START, "never")
    world = site.answers(may_change=False)
    told = site.ask("settings", world=world)["data"]
    assert (told["changeable"], told["why_fixed"]) == (False, "switched_off")
    entry = site.listed(world=world)[START]
    assert (entry["value"], entry["changeable"], entry["why_fixed"]) == ("never", False, "switched_off")
    assert site.listed(world=world)["repair.enabled"]["why_fixed"] == "file_only"
    assert site.refused("set_setting", world=world, id=START, value="always") == ("not_changeable", None)
    assert site.refused("reset_setting", world=world, id=START) == ("not_changeable", None)


def test_a_file_of_a_newer_version_is_told_and_left_alone(site: Site) -> None:
    site.path.write_text('{"format": 99}', encoding="utf-8")
    told = site.ask("settings")["data"]
    assert (told["problem"], told["changeable"], told["why_fixed"]) == ("newer", False, "newer_version")
    assert site.refused("set_setting", id=START, value="never") == ("not_changeable", None)
    assert site.refused("reset_setting", id=START) == ("not_changeable", None)
    assert site.path.read_text(encoding="utf-8") == '{"format": 99}'


def test_a_damaged_file_is_told_and_the_next_change_replaces_it(site: Site) -> None:
    site.path.write_bytes(b"{")
    told = site.ask("settings")["data"]
    assert (told["problem"], told["changeable"]) == ("damaged", True)
    assert site.ask("set_setting", id=START, value="never")["ok"] is True
    assert site.ask("settings")["data"]["problem"] is None


def test_settings_that_cannot_be_read_are_never_told_as_the_configured_ones(site: Site) -> None:
    site.path.mkdir()
    told = site.ask("settings")
    assert told["ok"] is False
    assert told["error"]["code"] == "internal_error"


def test_a_full_disk_is_not_stored_and_its_reason_stays_in_the_log(
    site: Site, caplog: pytest.LogCaptureFixture
) -> None:
    site.ask("set_setting", id=START, value="never")
    world = site.answers(seams=StoreSeams(fsync=_full_disk))
    assert site.refused("set_setting", world=world, id=START, value="on_error") == ("not_stored", None)
    assert os.strerror(errno.ENOSPC) in caplog.text
    assert site.listed()[START]["value"] == "never"


def test_a_site_whose_files_are_gone_stores_nothing_and_tells_no_path(site: Site) -> None:
    site.state.unlink()
    told = site.ask("set_setting", id=START, value="never")
    assert told["error"]["code"] == "not_stored"
    assert str(site.state.parent) not in json.dumps(told)


def test_a_state_file_of_another_user_or_none_can_read_stores_nothing(site: Site) -> None:
    stranger = SettingsFile(site.state, clock=FixedClock(NOW), user=os.geteuid() + 1)
    desk = settings_desk(CONFIGURED, store=stranger)
    world = answers(settings=SettingsAnswers(desk=desk, may_change=True, notifiers=("ntfy",)))
    assert site.refused("set_setting", world=world, id=START, value="never") == ("not_stored", None)
    site.state.unlink()
    site.state.mkdir()
    assert site.refused("set_setting", id=START, value="never") == ("not_stored", None)


def test_a_change_and_a_reset_stand_in_the_log(site: Site, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        site.ask("set_setting", id=MUTED, value=[])
        site.ask("reset_setting", id=START)
    assert [record.getMessage() for record in caplog.records if "Status socket" in record.getMessage()] == [
        f"Status socket: {MUTED} is empty now",
        f"Status socket: {START} is always now (reset)",
    ]


@pytest.fixture
def run() -> Iterator[Path]:
    # tmp_path is too long for a socket's address on some hosts.
    with TemporaryDirectory(prefix="stw-") as directory:
        yield Path(directory)


class _Asking(ClockedStop):
    """Sends one line as soon as the socket is there, which is before the first pass."""

    def __init__(self, path: Path, line: bytes) -> None:
        super().__init__(FakeClock(NOW), waits=3)
        self.path = path
        self.line = line
        self.answer: dict[str, Any] | None = None

    def is_set(self) -> bool:
        if self.answer is None and self.path.exists():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as caller:
                caller.settimeout(10)
                caller.connect(str(self.path))
                caller.sendall(self.line)
                with caller.makefile("rb") as told:
                    self.answer = json.loads(told.readline())
        return super().is_set()


@pytest.mark.parametrize("may_change", [True, False])
def test_a_change_asked_of_a_running_serve_holds_from_its_next_pass(
    home_site: FakeSite, tmp_path: Path, run: Path, *, may_change: bool
) -> None:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=600, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=0),
        messages=every_message(),
        state=StateSettings(directory=str(tmp_path)),
        api=ApiSettings(change_settings=may_change),
    )
    ntfy = SpyNotifier("ntfy")
    services = build_testing(site=home_site, now=NOW, doubles=ServeDoubles(runtime_directory=str(run)))
    line = b'{"version":1,"command":"set_setting","id":"messages.ntfy.first_pass_summary","value":"never"}\n'
    asking = _Asking(run / "api.sock", line)
    services.serve_loop(settings, notifiers=(ntfy,)).run(asking)
    assert asking.answer is not None
    assert asking.answer["ok"] is may_change
    # The start message went out before the socket was asked; the summary is the next one.
    assert len(ntfy.sent) == (1 if may_change else 2)


def test_the_notifiers_serve_sends_through_are_told(home_site: FakeSite, tmp_path: Path, run: Path) -> None:
    settings = WatchdogSettings(service_url="http://192.0.2.10:8000", state=StateSettings(directory=str(tmp_path)))
    services = build_testing(site=home_site, now=NOW, doubles=ServeDoubles(runtime_directory=str(run)))
    asking = _Asking(run / "api.sock", b'{"version":1,"command":"settings"}\n')
    services.serve_loop(settings, notifiers=(SpyNotifier("ntfy"),)).run(asking)
    assert asking.answer is not None
    told = asking.answer["data"]
    assert told["notifiers"] == ["ntfy"]
    # A setting of the other one is told all the same: what is changed for it holds once it is set up.
    assert START in [each["id"] for each in told["settings"]]
