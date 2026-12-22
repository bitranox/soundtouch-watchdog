"""The accept command end to end: real CLI, real state file, in-process site.

``serve``'s passes build the state first, through ``run_pass`` against the same state directory;
the command then runs through the testing composition, whose deadline timer never fires by itself
and whose exit function fails the test.
"""

from __future__ import annotations

import dataclasses
import errno
import json
import signal
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from conftest import own_user, runs_as_root
from lib_layered_config import Config
from lxml import etree

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, pass_config, state_file
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.memory.state import HeldElsewhere
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import FileStateStore, StoreSeams, state_store_opener
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, run_pass
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.policy import record_delivery

if TYPE_CHECKING:
    import os
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner, Result

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.ports import StateStore

NOW = 1_790_519_120
#: A control sequence in a configured path: OSC (set the window title), which click's test runner
#: leaves in place, unlike a CSI one, so only the watchdog's own stripping can keep it off a stream.
_OSC = "\x1b]0;x\x07"
STEP = 600
ONE = "F0F000000003"
TWO = "F0F00000000D"


def _data(tmp_path: Path) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "clock_tolerance_s": 30 * 86_400,
            "alerts": {"confirm_hold_s": 0},
            "state": {"directory": str(tmp_path / "state")},
        }
    }


def _factory(
    site: FakeSite, data: dict[str, Any], *, at: int, store: Callable[[StateStore], StateStore] | None = None
) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        services = dataclasses.replace(build_testing(site=site, now=at), get_config=get_config)
        if store is None:
            return services
        opened = services.open_state_store
        wrap = store

        def open_state_store(settings: WatchdogSettings, *, create: bool) -> StateStore:
            return wrap(opened(settings, create=create))

        return dataclasses.replace(services, open_state_store=open_state_store)

    return build


def _settings(data: dict[str, Any]) -> WatchdogSettings:
    return load_watchdog_settings(data)


def _serve_pass(site: FakeSite, data: dict[str, Any], *, at: int) -> PassOutcome:
    settings = _settings(data)
    store = state_store_opener(clock=FixedClock(at))(settings, create=True)
    opener = site_opener(transport=site.transport(), clock=FixedClock(at))
    with opener(settings) as access:
        outcome = run_pass(access, store, kind=PassKind.SITE, config=pass_config(settings, notifiers=("email",)))
    # Delivered and recorded, as the serve loop does after a pass.
    with store.lock():
        state = store.load()
        folded = outcome.folded
        keys = record_delivery(state.watch.keys, folded, alerts=folded.alerts, recoveries=folded.recoveries, now=at)
        state = replace(state, watch=replace(state.watch, keys=keys))
        if outcome.first_pass_summary_since is not None:
            state = state.first_pass_summary_delivered(due_since=outcome.first_pass_summary_since)
        store.save(state)
    return outcome


def _button_two_removed_in_the_player(site: FakeSite) -> None:
    speaker = site.speakers["192.0.2.11"]
    root = etree.fromstring(speaker.presets)
    for preset in root.findall("preset"):
        if preset.get("id") == "2":
            root.remove(preset)
    speaker.presets = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    document = json.loads(site.stored["192.0.2.11"])
    document["data"]["rows"] = [row for row in document["data"]["rows"] if row["slot"] != 2]
    site.stored["192.0.2.11"] = json.dumps(document).encode()


def _alerted_short(site: FakeSite, data: dict[str, Any]) -> None:
    _serve_pass(site, data, at=NOW)
    _button_two_removed_in_the_player(site)
    alerted = _serve_pass(site, data, at=NOW + STEP)
    assert [key.kind.value for key in alerted.folded.alerts] == ["short"]


def _errors(result: Result) -> list[str]:
    return [line for line in result.stderr.splitlines() if line.startswith("Error:")]


def _envelope(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


# --- what it prints and saves --------------------------------------------------------------------


def test_accept_takes_the_change_says_what_changed_and_saves(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _alerted_short(home_site, data)
    path = state_file(_settings(data).state)

    result = cli_runner.invoke(cli_mod.cli, ["accept"], obj=_factory(home_site, data, at=NOW + 2 * STEP))
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == f"state file: {path}"
    # Each named as it calls itself: the captured /info bodies carry these names.
    assert f"accepted      Speaker 2 ({ONE}): buttons 1, 2, 3, 4, 5, 6 -> 1, 3, 4, 5, 6" in lines
    assert f"accepted      Speaker 7 ({TWO}): unchanged" in lines
    assert "alert keys cleared: 1 (short: Speaker 2)" in lines
    assert lines[-1] == "saved"
    assert result.stderr == ""

    # The next serve pass says nothing: no recovery for a change the owner accepted.
    assert _serve_pass(home_site, data, at=NOW + 3 * STEP).routed["email"].message is None


def test_accept_json_prints_one_envelope_with_every_decision(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _alerted_short(home_site, data)

    result = cli_runner.invoke(cli_mod.cli, ["accept", "--json"], obj=_factory(home_site, data, at=NOW + 2 * STEP))
    assert result.exit_code == 0, result.output
    envelope = _envelope(result)
    assert (envelope["ok"], envelope["command"], envelope["skipped"]) == (True, "accept", [])
    data_ = envelope["data"]
    assert data_["state_file"] == str(state_file(_settings(data).state))
    assert (data_["dry_run"], data_["saved"], data_["stopped"], data_["service"]) == (False, True, False, "up")
    one = next(a for a in data_["accepted"] if a["device_id"] == ONE)
    # The speaker as every command's envelope names one: device id, name and address.
    assert (one["device_id"], one["name"], one["ip"]) == (ONE, "Speaker 2", "192.0.2.11")
    assert one["before"]["buttons"] == [1, 2, 3, 4, 5, 6]
    assert one["after"]["buttons"] == [1, 3, 4, 5, 6]
    assert one["after"]["account"] == "...0001"
    assert one["changes"] == ["buttons 1, 2, 3, 4, 5, 6 -> 1, 3, 4, 5, 6"]
    assert (data_["cleared"], data_["kept"]) == ([{"kind": "short", "subject": ONE}], [])
    assert (data_["retired"], data_["not_accepted"], data_["retiring_judged"]) == ([], [], True)


def _account_changed(site: FakeSite, account: bytes) -> None:
    speaker = site.speakers["192.0.2.11"]
    speaker.info = speaker.info.replace(b"<margeAccountUUID>1000001<", b"<margeAccountUUID>" + account + b"<")


def test_accept_json_tells_an_account_apart_from_one_ending_alike(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    _account_changed(home_site, b"2000001")

    result = cli_runner.invoke(cli_mod.cli, ["accept", "--json"], obj=_factory(home_site, data, at=NOW + STEP))
    assert result.exit_code == 0, result.output
    one = next(a for a in _envelope(result)["data"]["accepted"] if a["device_id"] == ONE)
    assert (one["before"]["account"], one["after"]["account"]) == ("...1000001", "...2000001")
    assert one["changes"] == ["account ...1000001 -> ...2000001"]


def test_accept_shows_as_many_account_characters_as_configured(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    data["watchdog"]["alerts"]["account_ending_chars"] = 6
    _serve_pass(home_site, data, at=NOW)
    _account_changed(home_site, b"1000002")

    result = cli_runner.invoke(cli_mod.cli, ["accept"], obj=_factory(home_site, data, at=NOW + STEP))
    assert result.exit_code == 0, result.output
    assert f"accepted      Speaker 2 ({ONE}): account ...000001 -> ...000002" in result.stdout.splitlines()


def test_a_key_the_reading_still_raises_is_named_as_kept_and_not_cleared(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    # Button 2 goes from both sides (accept settles it), button 3 from the speaker only (it cannot).
    _button_two_removed_in_the_player(home_site)
    speaker = home_site.speakers["192.0.2.11"]
    root = etree.fromstring(speaker.presets)
    for preset in root.findall("preset"):
        if preset.get("id") == "3":
            root.remove(preset)
    speaker.presets = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    _serve_pass(home_site, data, at=NOW + STEP)
    services = _factory(home_site, data, at=NOW + 2 * STEP)

    result = cli_runner.invoke(cli_mod.cli, ["accept"], obj=services)
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert "alert keys cleared: 0" in lines
    assert "alert keys kept: 1 (short: Speaker 2): the reading still raises them" in lines
    as_json = cli_runner.invoke(cli_mod.cli, ["accept", "--json"], obj=services)
    data_ = _envelope(as_json)["data"]
    assert (data_["cleared"], data_["kept"]) == ([], [{"kind": "short", "subject": ONE}])


def test_a_dry_run_prints_the_same_decisions_and_leaves_the_state_file_as_it_was(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _alerted_short(home_site, data)
    path = state_file(_settings(data).state)
    before = path.read_bytes()
    services = _factory(home_site, data, at=NOW + 2 * STEP)

    dry = cli_runner.invoke(cli_mod.cli, ["accept", "--dry-run"], obj=services)
    assert dry.exit_code == 0, dry.output
    assert path.read_bytes() == before
    assert dry.stdout.splitlines()[-1] == "dry run: nothing saved"
    dry_json = cli_runner.invoke(cli_mod.cli, ["accept", "--dry-run", "--json"], obj=services)
    assert path.read_bytes() == before
    assert (_envelope(dry_json)["data"]["dry_run"], _envelope(dry_json)["data"]["saved"]) == (True, False)

    real = cli_runner.invoke(cli_mod.cli, ["accept"], obj=services)
    assert real.exit_code == 0, real.output
    assert dry.stdout.splitlines()[:-1] == real.stdout.splitlines()[:-1]
    assert path.read_bytes() != before


def test_a_retired_speaker_and_one_not_accepted_are_named(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    home_site.list_only("192.0.2.12")
    home_site.speakers["192.0.2.12"].reachable = False

    result = cli_runner.invoke(cli_mod.cli, ["accept"], obj=_factory(home_site, data, at=NOW + STEP))
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert f"retired       Speaker 2 ({ONE}): no longer in the service's device list" in lines
    # It said nothing, so it is named as the device list names it.
    assert f"not accepted  Speaker 2 ({TWO}): did not answer" in lines
    # Every key of the retired speaker goes, a silent one included.
    assert "alert keys cleared: 1 (absolute-location: Speaker 2)" in lines
    assert lines[-1] == "saved"


def test_with_the_service_down_nothing_is_accepted_or_retired_and_it_exits_2(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    home_site.list_only("192.0.2.12")
    home_site.service_up = False
    path = state_file(_settings(data).state)
    before = path.read_bytes()
    services = _factory(home_site, data, at=NOW + STEP)

    result = cli_runner.invoke(cli_mod.cli, ["accept"], obj=services)
    assert result.exit_code == 2, result.output
    lines = result.stdout.splitlines()
    assert "no speaker retired: the service did not answer, so its device list was not read" in lines
    assert f"not accepted  Speaker 2 ({ONE}): the service's copy of its presets was not read" in lines
    assert lines[-1] == "nothing to accept: nothing saved"
    assert path.read_bytes() == before

    as_json = cli_runner.invoke(cli_mod.cli, ["accept", "--json"], obj=services)
    assert as_json.exit_code == 2
    envelope = _envelope(as_json)
    assert (envelope["ok"], envelope["data"]["saved"], envelope["data"]["service"]) == (False, False, "down")


def test_with_an_entry_that_is_not_an_address_in_the_device_list_nothing_is_retired_and_it_says_why(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    home_site.list_devices({"speaker-1.local": {}, "192.0.2.12": {"info": {"device_id": TWO, "name": "Speaker 7"}}})

    result = cli_runner.invoke(cli_mod.cli, ["accept"], obj=_factory(home_site, data, at=NOW + STEP))
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert (
        "no speaker retired: the service's device list holds entries that are not addresses "
        "('speaker-1.local'); a speaker may be one of them"
    ) in lines
    assert not [line for line in lines if line.startswith("retired")]
    as_json = cli_runner.invoke(cli_mod.cli, ["accept", "--json"], obj=_factory(home_site, data, at=NOW + STEP))
    assert (_envelope(as_json)["data"]["retired"], _envelope(as_json)["data"]["retiring_judged"]) == ([], False)


# --- refusals ------------------------------------------------------------------------------------


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_missing_state_file_exits_78_naming_the_path_and_serve(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    path = state_file(_settings(data).state)
    args = ["accept", "--json"] if as_json else ["accept"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(home_site, data, at=NOW))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert str(path) in error
    assert "only `serve` creates it" in error
    assert not path.parent.exists()
    assert home_site.requests == []
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["command"], envelope["error"]["kind"]) == (False, "accept", "config")
        assert str(path) in envelope["error"]["message"]
    else:
        # Refused with the settings, before the run says which state file it uses: the Error line
        # above names it.
        assert result.stdout == ""


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_state_file_another_user_owns_exits_78_naming_it_and_its_owner_before_locking(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    # As `sudo accept` meets serve's file: the running user differs from the file's owner.
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    path = state_file(_settings(data).state)
    path.with_name("state.json.lock").unlink()
    before = path.read_bytes()
    home_site.requests.clear()
    uid, owner = own_user()

    def as_another_user(store: StateStore) -> StateStore:
        return FileStateStore(store.path, clock=FixedClock(NOW), create=False, user=uid + 1)

    args = ["accept", "--json"] if as_json else ["accept"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(home_site, data, at=NOW + STEP, store=as_another_user))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert error == (
        f"Error: the state file {path} is owned by {owner}, not by the user running this command: "
        "run it as that user (the user serve runs as), never through sudo"
    )
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json"]
    assert path.read_bytes() == before
    assert home_site.requests == []
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["error"]["kind"]) == (False, "config")


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not search: POSIX modes, and root searches any directory",
)
@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_state_directory_this_user_may_not_reach_exits_78_naming_the_file_before_locking(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    # As the owner's login user meets install-service's private state directory.
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    path = state_file(_settings(data).state)
    path.with_name("state.json.lock").unlink()
    before = path.read_bytes()
    home_site.requests.clear()
    args = ["accept", "--json"] if as_json else ["accept"]
    path.parent.chmod(0o000)
    try:
        result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(home_site, data, at=NOW + STEP))
    finally:
        path.parent.chmod(0o700)
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert error == (
        f"Error: the user running this command may not read the state file {path} (permission denied): "
        "run it as the user serve runs as, never through sudo"
    )
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json"]
    assert path.read_bytes() == before
    assert home_site.requests == []
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["error"]["kind"]) == (False, "config")
        assert str(path) in envelope["error"]["message"]


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a file this user may not read: POSIX modes, and root reads any file",
)
@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_state_file_this_user_owns_but_may_not_read_exits_78_naming_it(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    # The directory is reachable and the file is this user's; only its mode forbids reading it.
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    path = state_file(_settings(data).state)
    home_site.requests.clear()
    args = ["accept", "--json"] if as_json else ["accept"]
    path.chmod(0o000)
    try:
        result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(home_site, data, at=NOW + STEP))
    finally:
        path.chmod(0o600)
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert error == (
        f"Error: the user running this command may not read the state file {path} (permission denied): "
        "run it as the user serve runs as, never through sudo"
    )
    assert home_site.requests == []
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["error"]["kind"]) == (False, "config")
        assert str(path) in envelope["error"]["message"]


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_state_path_that_is_a_directory_exits_78_naming_it_before_locking(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    path = state_file(_settings(data).state)
    path.mkdir(parents=True)
    args = ["accept", "--json"] if as_json else ["accept"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(home_site, data, at=NOW))
    assert result.exit_code == 78, result.output
    assert _errors(result) == [
        f"Error: the state file {path} is a directory, not a file: move it out of the way, and serve "
        "creates the state file there"
    ]
    # Refused before the lock: no lock file beside it.
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json"]
    assert home_site.requests == []
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["error"]["kind"]) == (False, "config")
        assert str(path) in envelope["error"]["message"]


def _name_refused(path: Path) -> os.stat_result:
    # What stat raises on a file system that refuses a character in a name (vfat, a network share).
    raise OSError(errno.EINVAL, "Invalid argument", str(path))


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_state_path_the_system_refuses_as_a_name_exits_78_with_the_control_characters_stripped(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    data["watchdog"]["state"] = {"directory": str(tmp_path / f"st{_OSC}ate")}

    def refusing_the_name(opened: StateStore) -> StateStore:
        return FileStateStore(opened.path, clock=FixedClock(NOW), create=False, seams=StoreSeams(stat=_name_refused))

    args = ["accept", "--json"] if as_json else ["accept"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(home_site, data, at=NOW, store=refusing_the_name))
    assert result.exit_code == 78, result.output
    assert "\x1b" not in result.stderr
    assert "\x1b" not in result.stdout
    clean = tmp_path / "st]0;xate" / "state.json"
    assert _errors(result) == [
        f"Error: the state file {clean} has a name this system refuses (a control character, or a character its "
        "file system does not allow): point the [watchdog.state] directory at a plain path"
    ]
    assert home_site.requests == []
    if as_json:
        assert (_envelope(result)["ok"], _envelope(result)["error"]["kind"]) == (False, "config")


def test_a_missing_state_file_under_a_control_character_is_named_stripped(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    # Looked up for real: the system finds nothing there.
    data = _data(tmp_path)
    data["watchdog"]["state"] = {"directory": str(tmp_path / f"st{_OSC}ate")}
    result = cli_runner.invoke(cli_mod.cli, ["accept"], obj=_factory(home_site, data, at=NOW))
    assert result.exit_code == 78, result.output
    assert "\x1b" not in result.stderr
    clean = tmp_path / "st]0;xate" / "state.json"
    expected = f"Error: no state file at {clean}: only `serve` creates it (is this the user serve runs as?)"
    assert _errors(result) == [expected]


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_corrupt_state_file_exits_2_and_is_left_for_serve(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    path = state_file(_settings(data).state)
    path.write_bytes(b"{not json")
    args = ["accept", "--json"] if as_json else ["accept"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(home_site, data, at=NOW + STEP))
    assert result.exit_code == 2, result.output
    (error,) = _errors(result)
    assert str(path) in error
    assert "`serve` moves it aside" in error
    assert path.read_bytes() == b"{not json"
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["error"]["kind"]) == (False, "state")


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_accept_says_it_waits_for_the_lock_and_gives_up_at_the_bound_with_exit_2(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    path = state_file(_settings(data).state)
    before = path.read_bytes()
    home_site.requests.clear()
    held: list[HeldElsewhere] = []

    def held_elsewhere(store: StateStore) -> StateStore:
        held.append(HeldElsewhere(store))
        return held[-1]

    args = ["accept", "--json"] if as_json else ["accept"]
    try:
        result = cli_runner.invoke(
            cli_mod.cli, args, obj=_factory(home_site, data, at=NOW + STEP, store=held_elsewhere)
        )
    finally:
        for store in held:
            store.__exit__(None, None, None)
    assert result.exit_code == 2, result.output
    lock = path.with_name("state.json.lock")
    waiting = [line for line in result.stderr.splitlines() if line.startswith("waiting")]
    assert waiting == [
        f"waiting for the state lock {lock}: another process holds it (a serve pass or another watchdog command)"
    ]
    (error,) = _errors(result)
    assert error == f"Error: the state lock {lock} stayed held for 330 s; nothing was read or changed"
    assert len(held[0].attempts) == 330
    assert home_site.requests == []
    assert path.read_bytes() == before
    if as_json:
        assert _envelope(result)["error"]["kind"] == "lock"


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_stop_signal_during_the_lock_wait_ends_accept_with_exit_2(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)
    held: list[HeldElsewhere] = []

    def raise_sigint_on_the_second(attempt: int) -> None:
        if attempt == 2:
            signal.raise_signal(signal.SIGINT)

    def held_elsewhere(store: StateStore) -> StateStore:
        held.append(HeldElsewhere(store, on_attempt=raise_sigint_on_the_second))
        return held[-1]

    before = signal.getsignal(signal.SIGINT)
    args = ["accept", "--json"] if as_json else ["accept"]
    try:
        result = cli_runner.invoke(
            cli_mod.cli, args, obj=_factory(home_site, data, at=NOW + STEP, store=held_elsewhere)
        )
    finally:
        for store in held:
            store.__exit__(None, None, None)
    assert result.exit_code == 2, result.output
    lock = state_file(_settings(data).state).with_name("state.json.lock")
    message = f"stopped while waiting for the state lock {lock}; nothing was read or changed"
    assert _errors(result) == [f"Error: {message}"]
    assert len(held[0].attempts) == 2
    assert signal.getsignal(signal.SIGINT) is before
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["command"]) == (False, "accept")
        assert envelope["error"] == {
            "kind": "lock",
            "message": message,
            "problems": [{"kind": "lock", "message": message}],
        }


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_stop_signal_once_accept_holds_the_lock_saves_nothing_and_exits_2(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, as_json: bool
) -> None:
    # SIGINT arrives as the lock is taken: accept reads, decides, and saves nothing.
    data = _data(tmp_path)
    _alerted_short(home_site, data)
    path = state_file(_settings(data).state)
    before = path.read_bytes()
    held: list[HeldElsewhere] = []

    def held_elsewhere(store: StateStore) -> StateStore:
        held.append(HeldElsewhere(store, free_on=1, on_attempt=lambda _n: signal.raise_signal(signal.SIGINT)))
        return held[-1]

    args = ["accept", "--json"] if as_json else ["accept"]
    try:
        result = cli_runner.invoke(
            cli_mod.cli, args, obj=_factory(home_site, data, at=NOW + 2 * STEP, store=held_elsewhere)
        )
    finally:
        for store in held:
            store.__exit__(None, None, None)
    assert result.exit_code == 2, result.output
    assert path.read_bytes() == before
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["data"]["stopped"], envelope["data"]["saved"]) == (False, True, False)
        assert envelope["data"]["cleared"] == [{"kind": "short", "subject": ONE}]
    else:
        assert result.stdout.splitlines()[-1] == "stopped: nothing saved"


def test_accept_without_a_service_url_refuses_with_78_and_a_json_envelope(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["accept", "--json"], obj=_factory(home_site, {"watchdog": {}}, at=NOW))
    assert result.exit_code == 78
    assert _envelope(result)["error"]["kind"] == "config"
    assert "watchdog.service_url is not set" in result.stderr


def test_a_crash_of_accept_itself_exits_2_with_an_internal_envelope(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("boom")

    def services() -> AppServices:
        return dataclasses.replace(_factory(home_site, data, at=NOW + STEP)(), run_accept=boom)

    result = cli_runner.invoke(cli_mod.cli, ["accept", "--json"], obj=services)
    assert result.exit_code == 2
    assert _errors(result) == ["Error: RuntimeError: boom"]
    assert _envelope(result)["error"] == {
        "kind": "internal",
        "message": "RuntimeError: boom",
        "problems": [{"kind": "internal", "message": "RuntimeError: boom"}],
    }


@pytest.mark.parametrize("flags", [[], ["--traceback"]], ids=["no-traceback", "traceback"])
def test_a_crash_of_accept_shows_its_traceback_only_when_asked(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, flags: list[str]
) -> None:
    data = _data(tmp_path)
    _serve_pass(home_site, data, at=NOW)

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("boom")

    def services() -> AppServices:
        return dataclasses.replace(_factory(home_site, data, at=NOW + STEP)(), run_accept=boom)

    result = cli_runner.invoke(cli_mod.cli, [*flags, "accept"], obj=services)
    assert result.exit_code == 2
    assert ("Traceback (most recent call last)" in result.stderr) is bool(flags)


#: A state path no command can ever use, and what the refusal says about it.
_NEVER_USABLE = [
    pytest.param("file-in-the-way", "can never exist", id="file-in-the-way"),
    pytest.param(
        "name-too-long",
        "longer than this system allows",
        id="name-too-long",
    ),
    pytest.param(
        "dangling-symlink",
        "on its path is a symbolic link that leads nowhere",
        id="dangling-symlink",
    ),
]


def _never_usable(tmp_path: Path, data: dict[str, Any], shape: str) -> None:
    # A file where the state directory belongs, a symbolic link there that leads nowhere, or a
    # directory name over the system's limit.
    if shape == "file-in-the-way":
        (tmp_path / "state").write_bytes(b"not a directory")
    elif shape == "dangling-symlink":
        (tmp_path / "state").symlink_to(tmp_path / "nowhere")
    else:
        data["watchdog"]["state"] = {"directory": str(tmp_path / ("a" * 300))}


@pytest.mark.parametrize(("shape", "says"), _NEVER_USABLE)
def test_a_state_path_that_can_never_exist_exits_78_and_never_says_only_serve_creates_it(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, shape: str, says: str
) -> None:
    data = _data(tmp_path)
    _never_usable(tmp_path, data, shape)
    result = cli_runner.invoke(cli_mod.cli, ["accept"], obj=_factory(home_site, data, at=NOW))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert says in error
    assert "only `serve` creates it" not in error
    assert home_site.requests == []
