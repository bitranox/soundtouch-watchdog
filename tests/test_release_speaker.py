"""``release-speaker``: one held speaker released by name under the state lock, every record kept.

The command runs end to end through the testing composition against the real file store, as
``repair-reset``'s tests run it.
"""

from __future__ import annotations

import dataclasses
import getpass
import json
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, state_file, state_lock_wait_s
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.memory.state import HeldElsewhere
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.account_repair import AccountRepairs, WedgeEntry
from soundtouch_watchdog.domain.repair_types import RefusalReason
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgePolicy, WedgeRecord, WedgeResult

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner, Result

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.ports import StateStore

NOW = 1_790_519_120
KITCHEN = "F0F000000001"
HALL = "F0F000000002"
PRESSING = "F0F000000003"
WINDOW_S = 6 * 3600
LOGGER = "soundtouch_watchdog.adapters.cli.commands.release_speaker"


def _stuck(name: str, result: WedgeResult = WedgeResult.DID_NOT_HOLD) -> WedgeRecord:
    after = AfterPress.STILL_WEDGED if result is WedgeResult.DID_NOT_HOLD else AfterPress.UNREAD
    return WedgeRecord(at=NOW - 900, name=name, account="1000001", result=result, after=after, reported=True)


HELD = (
    AccountRepairs.empty()
    .wedge_recorded(KITCHEN, _stuck("Kitchen"))
    .wedge_recorded(HALL, _stuck("Hall", WedgeResult.NOT_VERIFIED))
    .wedge_recorded(
        PRESSING,
        WedgeRecord(at=NOW - 60, name="Porch", account=None, result=WedgeResult.PRESSED, after=AfterPress.STANDBY),
    )
)


def _data(tmp_path: Path) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "alerts": {"timezone": "Europe/Vienna"},
            "state": {"directory": str(tmp_path / "state")},
        }
    }


def _store(data: dict[str, Any], *, create: bool = False) -> FileStateStore:
    return FileStateStore(state_file(load_watchdog_settings(data).state), clock=FixedClock(NOW), create=create)


def _saved(data: dict[str, Any], repairs: AccountRepairs) -> Path:
    store = _store(data, create=True)
    with store.lock():
        store.save(replace(store.load(), account_repairs=repairs))
    return store.path


def _repairs(data: dict[str, Any]) -> AccountRepairs:
    store = _store(data)
    with store.lock():
        return store.load().account_repairs


def _factory(
    data: dict[str, Any], *, store: Callable[[StateStore], StateStore] | None = None
) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        services = dataclasses.replace(build_testing(now=NOW), get_config=get_config)
        if store is None:
            return services
        opened, wrap = services.open_state_store, store

        def open_state_store(settings: WatchdogSettings, *, create: bool) -> StateStore:
            return wrap(opened(settings, create=create))

        return dataclasses.replace(services, open_state_store=open_state_store)

    return build


def _run(
    cli_runner: CliRunner,
    data: dict[str, Any],
    device_id: str,
    *,
    as_json: bool = False,
    store: Callable[[StateStore], StateStore] | None = None,
) -> Result:
    args = ["release-speaker", device_id, *(["--json"] if as_json else [])]
    return cli_runner.invoke(cli_mod.cli, args, obj=_factory(data, store=store))


def _envelope(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def test_release_speaker_releases_only_the_speaker_it_names(
    cli_runner: CliRunner, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    data = _data(tmp_path)
    _saved(data, HELD)
    caplog.set_level(logging.INFO, logger=LOGGER)
    result = _run(cli_runner, data, KITCHEN)
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[1:] == [
        f"released: Kitchen ({KITCHEN}), held since its POWER press at 2026-09-27 16:10 CEST ended did-not-hold; it "
        "may be pressed again once that press's window ends",
        f"released by {getpass.getuser()} at 2026-09-27 16:25 CEST (named by SUDO_USER, else the login, else the "
        "user id: not proof of identity)",
    ]
    after = _repairs(data)
    assert after.held_speakers() == (WedgeEntry(HALL, HELD.wedges[HALL]),)
    assert replace(after.wedges[KITCHEN], released=False) == HELD.wedges[KITCHEN]
    assert after.wedges[PRESSING] == HELD.wedges[PRESSING]
    # Its press's window still counts from the press.
    policy = WedgePolicy(enabled=True, dry_run=False, window_s=WINDOW_S, back_off_s=70, settle_s=5)
    inside = after.press_problem(KITCHEN, "1000001", now=NOW, policy=policy)
    assert inside is not None
    assert inside.reason is RefusalReason.IN_WINDOW
    assert [r.getMessage() for r in caplog.records] == [f"release-speaker by {getpass.getuser()}: released {KITCHEN}"]


def test_release_speaker_json_names_the_speaker_and_what_stays_held(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data, HELD)
    result = _run(cli_runner, data, KITCHEN, as_json=True)
    assert result.exit_code == 0, result.output
    assert _envelope(result) == {
        "ok": True,
        "command": "release-speaker",
        "data": {
            "state_file": str(path),
            "device_id": KITCHEN,
            "released": {"device_id": KITCHEN, "name": "Kitchen", "at": NOW - 900, "result": "did-not-hold"},
            "held": [
                {"device_id": KITCHEN, "name": "Kitchen", "at": NOW - 900, "result": "did-not-hold"},
                {"device_id": HALL, "name": "Hall", "at": NOW - 900, "result": "not-verified"},
            ],
            "released_by": getpass.getuser(),
            "released_at": NOW,
            "saved": True,
        },
        "skipped": [],
    }


def test_a_device_id_in_lower_case_releases_the_held_speaker(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The id check accepts either case, and repair names a speaker by its device id in any case;
    # the speaker is released under the id the state holds, which the output repeats.
    data = _data(tmp_path)
    _saved(data, HELD)
    result = _run(cli_runner, data, KITCHEN.lower(), as_json=True)
    assert result.exit_code == 0, result.output
    released = _envelope(result)["data"]["released"]
    assert (released["device_id"], released["name"]) == (KITCHEN, "Kitchen")
    after = _repairs(data)
    assert after.held_speakers() == (WedgeEntry(HALL, HELD.wedges[HALL]),)
    assert set(after.wedges) == set(HELD.wedges)


@pytest.mark.parametrize("device_id", [PRESSING, "F0F0000000FF"], ids=["holds-nothing", "unknown"])
def test_a_speaker_that_is_not_held_is_refused_and_the_held_ones_are_listed(
    cli_runner: CliRunner, tmp_path: Path, device_id: str
) -> None:
    data = _data(tmp_path)
    path = _saved(data, HELD)
    before = path.read_bytes()
    result = _run(cli_runner, data, device_id)
    assert result.exit_code == 1, result.output
    assert result.stdout.splitlines()[1] == (
        f"not held: {device_id} is not held by a POWER press; held now: Kitchen ({KITCHEN}), held since its POWER "
        f"press at 2026-09-27 16:10 CEST ended did-not-hold; Hall ({HALL}), held since its POWER press at "
        "2026-09-27 16:10 CEST ended not-verified"
    )
    envelope = _envelope(_run(cli_runner, data, device_id, as_json=True))
    assert (envelope["ok"], envelope["data"]["released"], envelope["data"]["saved"]) == (False, None, False)
    assert [entry["device_id"] for entry in envelope["data"]["held"]] == [KITCHEN, HALL]
    assert path.read_bytes() == before


def test_with_nothing_held_it_says_none(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    _saved(data, AccountRepairs.empty())
    result = _run(cli_runner, data, KITCHEN)
    assert result.exit_code == 1, result.output
    assert result.stdout.splitlines()[1] == f"not held: {KITCHEN} is not held by a POWER press; held now: none"


@pytest.mark.parametrize("device_id", ["F0F0\x1b[2J", "../state", ""], ids=["escape", "path", "empty"])
def test_a_malformed_device_id_is_refused_before_the_state_is_read(
    cli_runner: CliRunner, tmp_path: Path, device_id: str
) -> None:
    data = _data(tmp_path)
    path = _saved(data, HELD)
    before = path.read_bytes()
    result = _run(cli_runner, data, device_id)
    assert result.exit_code == 2, result.output
    assert "a device id is 1 to 64 letters and digits" in result.output
    assert path.read_bytes() == before


# --- the refusals: each line as run_or_refuse_state and state_error_refusal word it --------------


def test_a_lock_held_past_the_bound_exits_2_changing_nothing(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data, HELD)
    before = path.read_bytes()
    held: list[HeldElsewhere] = []

    def held_elsewhere(store: StateStore) -> StateStore:
        held.append(HeldElsewhere(store))
        return held[-1]

    try:
        result = _run(cli_runner, data, KITCHEN, as_json=True, store=held_elsewhere)
    finally:
        for store in held:
            store.__exit__(None, None, None)
    assert result.exit_code == 2, result.output
    lock = path.with_name("state.json.lock")
    wait_s = state_lock_wait_s(load_watchdog_settings(data))
    message = f"the state lock {lock} stayed held for {wait_s:g} s; nothing was changed"
    assert f"Error: {message}" in result.stderr.splitlines()
    error = _envelope(result)["error"]
    assert (error["kind"], error["message"]) == ("lock", message)
    assert path.read_bytes() == before


def test_a_corrupt_state_file_exits_2_and_is_left_for_serve(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data, HELD)
    path.write_bytes(b"not json")
    result = _run(cli_runner, data, KITCHEN, as_json=True)
    assert result.exit_code == 2, result.output
    error = _envelope(result)["error"]
    assert error["kind"] == "state"
    assert str(path) in error["message"]
    assert f"Error: {error['message']}" in result.stderr.splitlines()
    assert path.read_bytes() == b"not json"


def test_without_a_state_file_it_exits_78_naming_the_path(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    result = _run(cli_runner, data, KITCHEN, as_json=True)
    assert result.exit_code == 78, result.output
    assert str(state_file(load_watchdog_settings(data).state)) in result.stderr
    assert _envelope(result)["error"]["kind"] == "config"
