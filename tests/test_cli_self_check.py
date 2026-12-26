"""The self-check command end to end: real CLI, a real state file and directory, a real state lock.

The state is written the way serve writes it (``FileStateStore``, serve's own store), then
self-check reads it as the configuration says. Its permissions are set with real modes; a lock
"another process" holds is a second ``FileLock`` on the same lock file, which the OS treats as
another holder.
"""

from __future__ import annotations

import dataclasses
import errno
import json
import logging
import os
import tempfile
import threading
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from conftest import own_user, runs_as_root
from filelock import FileLock
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import AlertSettings, load_watchdog_settings, pass_config, state_file
from soundtouch_watchdog.adapters.memory import KnownPrograms
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    OTHER_ACCOUNT,
    PEER,
    SIX,
    TARGET,
    account_plan,
    account_site,
    orion_rows,
    presets_body,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import FileStateStore, StoreSeams, probe_state_access
from soundtouch_watchdog.adapters.state.access import LEFTOVER_PROBE_AGE_S, ProbeSeams
from soundtouch_watchdog.adapters.state.settings_file import SettingsFile
from soundtouch_watchdog.application.self_check import AccountRepairState, SelfCheckConfig
from soundtouch_watchdog.application.state import CorruptNotice, FailingPasses, StoredState
from soundtouch_watchdog.application.watch_pass import PassKind, run_pass
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    RepairLatch,
    latch_words,
)
from soundtouch_watchdog.domain.baseline import ACCOUNT_ENDING_CHARS, Baseline
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.notify import NotifierHealth, NotifierStreak
from soundtouch_watchdog.domain.presence import Presence, SlotHeld
from soundtouch_watchdog.domain.readings import DeviceRef
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.watch import AlertKey, KeyState
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager

    from click.testing import CliRunner, Result

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.application.self_check import StateAccess

NOW = 1_790_519_120
#: A control sequence in a configured path: OSC (set the window title), which click's test runner
#: leaves in place, unlike a CSI one, so only the watchdog's own stripping can keep it off a stream.
_OSC = "\x1b]0;x\x07"
SITE_PASS_S = 600
#: How long a test waits for a command it ran in a thread; never the behaviour under test.
JOIN_S = 20.0
UNWRITABLE_DIRECTORY_AS_A_USER = pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not write, and root writes past any mode",
)
UNWRITABLE_FILE_AS_A_USER = pytest.mark.skipif(runs_as_root(), reason="root writes past any file mode")
UNOPENABLE_LOCK_FILE_AS_A_USER = pytest.mark.skipif(runs_as_root(), reason="root opens a file past any mode")


def _data(tmp_path: Path, **watchdog: Any) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "alerts": {"timezone": "Europe/Vienna"},
            "ntfy": {"topic": "watchdog-home"},
            "state": {"directory": str(tmp_path / "state")},
            **watchdog,
        }
    }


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
        opened = services.open_state_store
        wrap = store

        def open_state_store(settings: WatchdogSettings, *, create: bool) -> StateStore:
            return wrap(opened(settings, create=create))

        return dataclasses.replace(services, open_state_store=open_state_store)

    return build


def _path(data: dict[str, Any]) -> Path:
    return state_file(load_watchdog_settings(data).state)


def _healthy(state: StoredState) -> StoredState:
    return replace(state, watch=replace(state.watch, last_pass_at=NOW - 300))


def _saved(data: dict[str, Any], edit: Callable[[StoredState], StoredState] = _healthy) -> Path:
    """The state file as serve's store writes it, holding ``edit`` of a fresh state."""
    store = FileStateStore(_path(data), clock=FixedClock(NOW), create=True)
    with store.lock():
        store.save(edit(store.load()))
    return store.path


def _run(cli_runner: CliRunner, data: dict[str, Any], *, as_json: bool = False, **kwargs: Any) -> Result:
    args = ["self-check", "--json"] if as_json else ["self-check"]
    return cli_runner.invoke(cli_mod.cli, args, obj=_factory(data, **kwargs))


def _envelope(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def _problems(result: Result) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith("problem:")]


def _kinds(result: Result) -> list[str]:
    return [problem["kind"] for problem in _envelope(result)["data"]["problems"]]


def _errors(result: Result) -> list[str]:
    return [line for line in result.stderr.splitlines() if line.startswith("Error:")]


# --- all good -----------------------------------------------------------------------------------


def test_all_good_lists_every_fact_and_exits_0(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        f"state file:       {path}",
        "notifiers:        ntfy",
        "heartbeat:        not configured",
        "status socket:    in the service's runtime directory",
        "repair:           off",
        "state lock:       free",
        "state directory:  this user may create files",
        "state file write: this user may write it",
        "last pass:        2026-09-27 16:20 CEST, 300 s ago (site interval 600 s)",
        "failing passes:   0",
        "corrupt notice:   none",
        "alerting keys:    0",
        "notifier health:  no notifier failing",
        "repair latch:     none",
        "repair running:   none",
        "repair pending:   none",
        "all good",
    ]
    assert result.stderr == ""


def test_all_good_as_json_is_one_ok_envelope(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, heartbeat={"secret_url": "https://hc.example/ping/HC-URL-SENTINEL"})
    path = _saved(data)
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 0, result.output
    envelope = _envelope(result)
    assert (envelope["ok"], envelope["command"], envelope["skipped"]) == (True, "self-check", [])
    assert envelope["data"] == {
        "verdict": "ok",
        "state_file": str(path),
        "checked_at": NOW,
        "notifiers": ["ntfy"],
        "heartbeat": True,
        "status_socket": {"enabled": True, "path": None},
        "changed_settings": {
            "ids": [],
            "ignored": 0,
            "problem": None,
            "repairs_paused": [],
            "sends_nothing": False,
        },
        "site_pass_s": SITE_PASS_S,
        "repair_modes": {},
        "state_lock": "free",
        "state_directory_writable": True,
        "state_file_writable": True,
        "state": {
            "last_pass_at": NOW - 300,
            "last_pass_age_s": 300,
            "last_pass_stale": False,
            "failing_passes": {"consecutive": 0, "since": None, "reported": False},
            "corrupt_notice": None,
            "alerting_keys": 0,
            "notifier_streaks": {},
            "account_repair": {"latch": None, "in_progress": [], "pending": []},
        },
        "problems": [],
        # The defaults' figure for a one-wave site, as serve's docstring derives it.
        "stop_latency": {"seconds": 381.0, "speaker_waves": 1, "stream_waves": 1, "speakers_in_state": 0},
    }
    assert "HC-URL-SENTINEL" not in result.output


@pytest.mark.parametrize(
    ("api", "said", "record"),
    [
        ({"enabled": False}, "off", {"enabled": False, "path": None}),
        ({"socket_path": "/srv/w.sock"}, "/srv/w.sock", {"enabled": True, "path": "/srv/w.sock"}),
    ],
)
def test_the_status_socket_is_shown_as_it_is_set_and_never_as_a_problem(
    cli_runner: CliRunner, tmp_path: Path, api: dict[str, object], said: str, record: dict[str, object]
) -> None:
    data = _data(tmp_path, api=api)
    _saved(data)
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert f"status socket:    {said}" in result.stdout.splitlines()
    assert _envelope(_run(cli_runner, data, as_json=True))["data"]["status_socket"] == record


# --- the repair status -------------------------------------------------------------------------------

#: A live account repair loads only with a budget and a deadline that carry one of all six buttons.
_LIVE_ACCOUNT = {
    "intervals": {"pass_deadline_s": 441},
    "repair": {
        "enabled": True,
        "dry_run": False,
        "kinds": ["account-short"],
        "speaker_service_url": "http://192.0.2.10:8000",
        "repair_budget_s": 245,
        "account": {"dry_run": False},
    },
}
_DRY_BOTH = {
    "intervals": {"pass_deadline_s": 441},
    "repair": {
        "enabled": True,
        "kinds": ["clock-reset", "account-short"],
        "speaker_service_url": "http://192.0.2.10:8000",
    },
}


@pytest.mark.parametrize(
    ("watchdog", "line", "modes"),
    [
        ({}, "off", {}),
        (
            _DRY_BOTH,
            "account-short dry run, clock-reset dry run",
            # A token in JSON, the words in the text: a consumer matches "dry-run" as one word.
            {"account-short": "dry-run", "clock-reset": "dry-run"},
        ),
        (_LIVE_ACCOUNT, "account-short live", {"account-short": "live"}),
    ],
    ids=["off", "both-dry", "account-live"],
)
def test_each_repair_kind_s_effective_mode_is_listed(
    cli_runner: CliRunner, tmp_path: Path, watchdog: dict[str, Any], line: str, modes: dict[str, str]
) -> None:
    data = _data(tmp_path, **watchdog)
    _saved(data)
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert f"repair:           {line}" in result.stdout.splitlines()
    as_json = _run(cli_runner, data, as_json=True)
    assert _envelope(as_json)["data"]["repair_modes"] == modes


LATCH = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail="account ...0001: spread")
#: What the report and self-check say beside a spread: a person's own edit in the window reads as one.
BY_HAND = "If you changed a preset yourself in the window, reset with `soundtouch-watchdog repair-reset`."


def _latched_and_pending(state: StoredState) -> StoredState:
    # The repair of the account waits for its peer to be judged, and the site is latched off.
    record = AccountRepairRecord(
        at=NOW - 120,
        result=RepairResult.NOT_VERIFIED,
        target=TARGET.device_id,
        writes=(),
        before={TARGET.device_id: SIX, PEER.device_id: SIX},
        after={TARGET.device_id: SIX},
        pending_verify=(PEER.device_id,),
        detail="adopted button 3",
    )
    repairs = AccountRepairs(records={ACCOUNT: record}, views={}, latch=LATCH)
    return replace(_with_speakers(3)(state), account_repairs=repairs)


def test_the_latch_and_a_repair_waiting_to_be_judged_are_listed_and_are_no_problem(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _saved(data, _latched_and_pending)
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[-4:] == [
        "repair latch:     Automatic preset repair is latched off since 2026-09-27 16:24 CEST: account ...0001: "
        "spread. Reset it with `soundtouch-watchdog repair-reset`. If you changed a preset yourself in the window, "
        "reset with `soundtouch-watchdog repair-reset`.",
        "repair running:   none",
        f"repair pending:   account ...0001, repaired 2026-09-27 16:23 CEST: {PEER.name} not judged yet",
        "all good",
    ]
    repair = _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]["account_repair"]
    assert repair == {
        "latch": {"since": NOW - 60, "reason": "spread", "detail": "account ...0001: spread", "hint": BY_HAND},
        "in_progress": [],
        "pending": [{"account": "...0001", "at": NOW - 120, "speakers": [PEER.device_id]}],
    }


def test_a_site_with_every_repair_kind_names_them_all_in_the_latch_line(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, repair={"kinds": ["account-short", "clock-reset", "wedged"]})

    def latched(state: StoredState) -> StoredState:
        latch = RepairLatch(since=NOW - 60, reason=LatchReason.STATE_REPLACED, detail="account ...0001: why")
        return replace(state, account_repairs=replace(AccountRepairs.empty(), latch=latch))

    _saved(data, latched)
    assert (
        "repair latch:     Automatic preset and POWER-press repair is latched off since 2026-09-27 16:24 CEST: "
        "account ...0001: why. The clock repair is not latched and keeps running. Reset it with "
        "`soundtouch-watchdog repair-reset`."
    ) in _run(cli_runner, data).stdout.splitlines()


@pytest.mark.parametrize("reason", [reason for reason in LatchReason if reason is not LatchReason.SPREAD])
def test_only_a_spread_latch_says_a_person_s_own_edit_reads_as_one(
    cli_runner: CliRunner, tmp_path: Path, reason: LatchReason
) -> None:
    data = _data(tmp_path)

    def latched(state: StoredState) -> StoredState:
        latch = RepairLatch(since=NOW - 60, reason=reason, detail="account ...0001: why")
        return replace(state, account_repairs=replace(AccountRepairs.empty(), latch=latch))

    _saved(data, latched)
    assert (
        "repair latch:     Automatic preset repair is latched off since 2026-09-27 16:24 CEST: account ...0001: why. "
        "Reset it with `soundtouch-watchdog repair-reset`."
    ) in _run(cli_runner, data).stdout.splitlines()
    assert _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]["account_repair"]["latch"]["hint"] is None


def test_two_accounts_ending_alike_are_shown_by_one_ending_that_tells_them_apart(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # 1000001 and 2000001 end alike at the configured four characters: every account of the output
    # is shown by the one ending that tells them apart, as a pass's messages show them.
    data = _data(tmp_path)

    def two(state: StoredState) -> StoredState:
        pending = _latched_and_pending(state).account_repairs.records[ACCOUNT]
        records = {ACCOUNT: pending, OTHER_ACCOUNT: pending}
        return replace(_with_speakers(3)(state), account_repairs=AccountRepairs(records=records, views={}))

    _saved(data, two)
    lines = _run(cli_runner, data).stdout.splitlines()
    assert (
        f"repair pending:   account ...1000001, repaired 2026-09-27 16:23 CEST: {PEER.name} not judged yet; "
        f"account ...2000001, repaired 2026-09-27 16:23 CEST: {PEER.name} not judged yet"
    ) in lines
    pending = _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]["account_repair"]["pending"]
    assert [repair["account"] for repair in pending] == ["...1000001", "...2000001"]


def test_an_account_is_shown_by_the_configured_ending(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, alerts={"timezone": "Europe/Vienna", "account_ending_chars": 6})
    _saved(data, _latched_and_pending)
    assert f"repair pending:   account ...000001, repaired 2026-09-27 16:23 CEST: {PEER.name} not judged yet" in (
        _run(cli_runner, data).stdout.splitlines()
    )
    pending = _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]["account_repair"]["pending"]
    assert [repair["account"] for repair in pending] == ["...000001"]


def test_a_press_in_progress_is_shown_as_a_press_beside_the_account_repair(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # A POWER press keeps its own entry: the account repair's entry and its words stay as they were.
    data = _data(tmp_path)

    def running(state: StoredState) -> StoredState:
        begun = AccountRepairs.empty().begun(account_plan(), at=NOW - 30)
        pressing = WedgeRecord(at=NOW - 20, name="Kitchen", account=OTHER_ACCOUNT, result=WedgeResult.IN_PROGRESS)
        return replace(_with_speakers(3)(state), account_repairs=begun.wedge_recorded("F0F000000003", pressing))

    _saved(data, running)
    state = _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]
    assert state["account_repair"] == {
        "latch": None,
        "in_progress": [{"account": "...0001", "at": NOW - 30, "speakers": [TARGET.device_id, PEER.device_id]}],
        "pending": [],
        "presses_in_progress": [{"device_id": "F0F000000003", "name": "Kitchen", "at": NOW - 20}],
    }
    (line,) = [line for line in _run(cli_runner, data).stdout.splitlines() if line.startswith("repair running:")]
    assert line == (
        f"repair running:   account ...0001 since 2026-09-27 16:24 CEST ({TARGET.name}, {PEER.name}): running while "
        "another process holds the state lock, else stopped, and the next pass latches it interrupted; POWER press "
        "on Kitchen (F0F000000003) since 2026-09-27 16:25 CEST: running while another process holds the state "
        "lock, else stopped, and the next pass latches it interrupted"
    )


def test_a_held_speaker_is_listed_with_the_manual_step_and_nothing_is_released(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    stuck = WedgeRecord(
        at=NOW - 900,
        name="Kitchen",
        account=OTHER_ACCOUNT,
        result=WedgeResult.DID_NOT_HOLD,
        after=AfterPress.STILL_WEDGED,
        reported=True,
    )

    def held(state: StoredState) -> StoredState:
        repairs = AccountRepairs.empty().wedge_recorded("F0F000000003", stuck)
        return replace(_with_speakers(3)(state), account_repairs=repairs)

    path = _saved(data, held)
    before = path.read_bytes()
    state = _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]
    assert state["account_repair"].get("held_speakers") == [
        {"device_id": "F0F000000003", "name": "Kitchen", "at": NOW - 900, "result": "did-not-hold"}
    ]
    held_lines = [line for line in _run(cli_runner, data).stdout.splitlines() if line.startswith("repair held:")]
    assert held_lines == [
        "repair held:      Kitchen (F0F000000003) since its POWER press at 2026-09-27 16:10 CEST ended did-not-hold: "
        "not pressed again; restart the speaker (pull its power plug, then plug it back in), then run "
        "`soundtouch-watchdog release-speaker F0F000000003`"
    ]
    assert path.read_bytes() == before


def test_a_lock_free_reader_shows_a_repair_in_progress_not_a_latch(cli_runner: CliRunner, tmp_path: Path) -> None:
    # Another process holds the state lock and has saved its write-ahead record. self-check shows
    # the record as the file holds it and changes nothing; the next pass, a lock holder, latches it.
    data = _data(tmp_path)

    def running(state: StoredState) -> StoredState:
        begun = AccountRepairs.empty().begun(account_plan(), at=NOW - 30)
        return replace(_with_speakers(3)(state), account_repairs=begun)

    path = _saved(data, running)
    before = path.read_bytes()
    holder = FileLock(path.with_name("state.json.lock"), fallback_to_soft=False, thread_local=False)
    holder.acquire(timeout=0)
    try:
        result = _run(cli_runner, data, as_json=True)
        text = _run(cli_runner, data)
    finally:
        holder.release()
    assert result.exit_code == 0, result.output
    state = _envelope(result)["data"]["state"]
    assert state["account_repair"] == {
        "latch": None,
        "in_progress": [{"account": "...0001", "at": NOW - 30, "speakers": [TARGET.device_id, PEER.device_id]}],
        "pending": [],
    }
    assert (
        f"repair running:   account ...0001 since 2026-09-27 16:24 CEST ({TARGET.name}, {PEER.name}): running while "
        "another process holds the state lock, else stopped, and the next pass latches it interrupted"
    ) in text.stdout.splitlines()
    assert path.read_bytes() == before
    store = FileStateStore(path, clock=FixedClock(NOW), create=False)
    with store.lock():
        assert store.load().account_repairs.records[ACCOUNT].result is RepairResult.IN_PROGRESS
    _pass_over(path, data)
    with store.lock():
        latch = store.load().account_repairs.latch
    assert latch is not None
    assert latch.reason is LatchReason.INTERRUPTED


def _pass_over(path: Path, data: dict[str, Any]) -> None:
    """One regular pass over the account's site with the account repair dry, as serve runs it."""
    settings = load_watchdog_settings(data)
    store = FileStateStore(path, clock=FixedClock(NOW + 60), create=False)
    opener = site_opener(transport=account_site().transport(), clock=FixedClock(NOW + 60))
    with opener(settings) as access:
        run_pass(access, store, kind=PassKind.SITE, config=pass_config(settings, notifiers=("ntfy",)))


# --- the stop latency install-service sizes the unit from ------------------------------------------


def _with_speakers(count: int) -> Callable[[StoredState], StoredState]:
    def edit(state: StoredState) -> StoredState:
        baselines = {
            f"F0F0000000{index:02d}": Baseline(
                DeviceRef(f"192.0.2.{index + 10}", f"F0F0000000{index:02d}", f"Speaker {index}"), "", (), NOW
            )
            for index in range(count)
        }
        return _healthy(replace(state, watch=replace(state.watch, baselines=baselines)))

    return edit


@pytest.mark.parametrize(
    ("in_state", "args", "expected"),
    [
        (17, (), {"seconds": 501.0, "speaker_waves": 3, "stream_waves": 1, "speakers_in_state": 17}),
        (3, ("--speakers", "17"), {"seconds": 501.0, "speaker_waves": 3, "stream_waves": 1, "speakers_in_state": 3}),
        (17, ("--speakers", "3"), {"seconds": 501.0, "speaker_waves": 3, "stream_waves": 1, "speakers_in_state": 17}),
        (0, ("--streams", "10"), {"seconds": 396.0, "speaker_waves": 1, "stream_waves": 2, "speakers_in_state": 0}),
    ],
    ids=["the-state-knows-more", "the-option-names-more", "the-larger-wins", "streams"],
)
def test_the_stop_latency_is_sized_for_the_larger_of_the_state_and_the_options(
    cli_runner: CliRunner, tmp_path: Path, in_state: int, args: tuple[str, ...], expected: dict[str, Any]
) -> None:
    data = _data(tmp_path)
    _saved(data, _with_speakers(in_state))
    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json", *args], obj=_factory(data))
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["stop_latency"] == expected


def test_the_stop_latency_is_reported_without_a_state_file_too(cli_runner: CliRunner, tmp_path: Path) -> None:
    # Before serve's first start, install-service still needs the figure for the unit.
    result = _run(cli_runner, _data(tmp_path), as_json=True)
    assert result.exit_code == 78, result.output
    assert _envelope(result)["data"]["stop_latency"]["seconds"] == 381.0


def test_the_check_writes_nothing_and_leaves_no_probe_file(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    before = path.read_bytes(), path.stat().st_mtime_ns
    assert _run(cli_runner, data).exit_code == 0
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    # The lock file is the one any holder leaves: kept after a release.
    assert sorted({p.name for p in path.parent.iterdir()} - {"state.json.lock"}) == ["state.json"]


# --- problems (exit 1) --------------------------------------------------------------------------


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_no_notifier_is_a_problem_and_exits_1(cli_runner: CliRunner, tmp_path: Path, as_json: bool) -> None:
    data = _data(tmp_path, ntfy={"topic": ""})
    _saved(data)
    result = _run(cli_runner, data, as_json=as_json)
    assert result.exit_code == 1, result.output
    if as_json:
        assert _kinds(result) == ["no-notifier"]
        assert (_envelope(result)["ok"], _envelope(result)["data"]["verdict"]) == (False, "problems")
    else:
        assert "notifiers:        none" in result.stdout.splitlines()
        (problem,) = _problems(result)
        assert "no notifier is configured" in problem
        assert result.stdout.splitlines()[-1] == "1 problem(s) found"


ALL_OFF: dict[str, bool] = dict.fromkeys(
    (
        "start",
        "corrupt_state",
        "alerts",
        "recoveries",
        "first_pass_summary",
        "failing_passes",
        "passes_complete_again",
        "repairs",
        "wifi_report",
    ),
    False,
)


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_every_message_switched_off_for_every_notifier_is_a_problem_and_exits_1(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path, messages={"ntfy": ALL_OFF})
    _saved(data)
    result = _run(cli_runner, data, as_json=as_json)
    assert result.exit_code == 1, result.output
    if as_json:
        assert _kinds(result) == ["sends-nothing"]
        assert _envelope(result)["data"]["verdict"] == "problems"
    else:
        (problem,) = _problems(result)
        assert "[watchdog.messages" in problem
        assert "serve would send nothing" in problem


#: The seven switches older than ``repairs``, all off; ``repairs`` stays at its default, on.
SEVEN_OFF = {key: False for key in ALL_OFF if key != "repairs"}


@pytest.mark.parametrize(
    ("repair", "problem"),
    [({}, ["sends-nothing"]), ({"enabled": True, "kinds": ["clock-reset"]}, [])],
    ids=["clock-repair-off", "clock-repair-dry-run"],
)
def test_the_repairs_switch_alone_sends_something_only_while_the_clock_repair_is_on(
    cli_runner: CliRunner, tmp_path: Path, repair: dict[str, Any], problem: list[str]
) -> None:
    data = _data(tmp_path, messages={"ntfy": SEVEN_OFF}, repair=repair, intervals={"pass_deadline_s": 346})
    _saved(data)
    result = _run(cli_runner, data, as_json=True)
    assert _kinds(result) == problem, result.output
    assert result.exit_code == (1 if problem else 0), result.output


def test_one_switch_left_on_is_no_sends_nothing_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, messages={"ntfy": {**ALL_OFF, "alerts": True}})
    _saved(data)
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 0, result.output
    assert _kinds(result) == []


EMAIL_SECTION = {
    "smtp_hosts": ["smtp.test.com:587"],
    "from_address": "sender@test.com",
    "recipients": ["recipient@test.com"],
}


def _both_notifiers(tmp_path: Path, *, email_messages: Mapping[str, bool]) -> dict[str, Any]:
    data = _data(tmp_path, messages={"email": email_messages})
    data["email"] = EMAIL_SECTION
    return data


def _email_failed(failures: int) -> Callable[[StoredState], StoredState]:
    streak = NotifierHealth(streaks={"email": NotifierStreak(failures=failures, last_reason="HTTP 403")})
    return lambda state: replace(_healthy(state), notifier_health=streak)


def test_a_notifier_with_every_switch_off_raises_no_notifier_failing_problem(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _both_notifiers(tmp_path, email_messages=ALL_OFF)
    _saved(data, _email_failed(3))
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 0, result.output
    assert _kinds(result) == []


def test_the_same_streak_with_one_switch_on_still_raises_notifier_failing(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _both_notifiers(tmp_path, email_messages={**ALL_OFF, "start": True})
    _saved(data, _email_failed(3))
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 1, result.output
    assert _kinds(result) == ["notifier-failing"]


def test_a_notifier_failing_problem_names_its_notifier_and_no_other_problem_carries_the_key(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # install-service tells a notifier failing since its start from one failing before it by this name.
    data = _both_notifiers(tmp_path, email_messages={**ALL_OFF, "start": True})

    def failing_and_stale(state: StoredState) -> StoredState:
        failed = _email_failed(3)(state)
        return replace(failed, watch=replace(failed.watch, last_pass_at=NOW - 2 * SITE_PASS_S - 1))

    _saved(data, failing_and_stale)
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 1, result.output
    problems = _envelope(result)["data"]["problems"]
    assert [(problem["kind"], problem.get("notifier", "absent")) for problem in problems] == [
        ("last-pass-stale", "absent"),
        ("notifier-failing", "email"),
    ]


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_stale_last_pass_is_reported(cli_runner: CliRunner, tmp_path: Path, as_json: bool) -> None:
    data = _data(tmp_path)

    def stale(state: StoredState) -> StoredState:
        return replace(state, watch=replace(state.watch, last_pass_at=NOW - 2 * SITE_PASS_S - 1))

    _saved(data, stale)
    result = _run(cli_runner, data, as_json=as_json)
    assert result.exit_code == 1, result.output
    if as_json:
        assert _kinds(result) == ["last-pass-stale"]
        assert _envelope(result)["data"]["state"]["last_pass_stale"] is True
    else:
        assert _problems(result) == [
            "problem:          the last completed pass started 1201 s ago, more than 2 site intervals of 600 s: "
            "serve is not running, or its passes fail"
        ]


def test_the_stale_limit_follows_its_configured_number_of_site_intervals(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, intervals={"stale_after_site_intervals": 3})

    def three_intervals_ago(state: StoredState) -> StoredState:
        return replace(state, watch=replace(state.watch, last_pass_at=NOW - 3 * SITE_PASS_S))

    def past_three_intervals(state: StoredState) -> StoredState:
        return replace(state, watch=replace(state.watch, last_pass_at=NOW - 3 * SITE_PASS_S - 1))

    _saved(data, three_intervals_ago)
    assert _run(cli_runner, data).exit_code == 0
    _saved(data, past_three_intervals)
    result = _run(cli_runner, data)
    assert result.exit_code == 1, result.output
    assert _problems(result) == [
        "problem:          the last completed pass started 1801 s ago, more than 3 site intervals of 600 s: "
        "serve is not running, or its passes fail"
    ]


def test_a_last_pass_two_intervals_old_is_not_stale_yet(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)

    def on_the_edge(state: StoredState) -> StoredState:
        return replace(state, watch=replace(state.watch, last_pass_at=NOW - 2 * SITE_PASS_S))

    _saved(data, on_the_edge)
    assert _run(cli_runner, data).exit_code == 0


def test_no_completed_pass_is_reported(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    _saved(data, lambda state: state)
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 1, result.output
    assert _kinds(result) == ["no-pass-yet"]


def test_what_the_state_owes_the_owner_is_listed(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    alerting = KeyState(
        streak=20,
        first_seen_at=NOW - 9000,
        last_seen_at=NOW - 300,
        subject_name="Speaker 1",
        detail="did not answer",
        alerted=True,
        last_alert_at=NOW - 3000,
    )
    recovered = replace(alerting, cleared_at=NOW - 300)

    def owing(state: StoredState) -> StoredState:
        watch = replace(
            state.watch,
            last_pass_at=NOW - 2400,
            keys={
                AlertKey(FindingKind.UNREACHABLE, "F0F000000001"): alerting,
                AlertKey(FindingKind.SHORT, "F0F000000001"): recovered,
            },
        )
        return replace(
            state,
            watch=watch,
            failing_passes=FailingPasses(consecutive=4, since=NOW - 1800, reported=NOW - 1800),
            corrupt_notice=CorruptNotice(moved_to=_path(data).with_name("state.json.corrupt-1"), found_at=NOW - 60),
            notifier_health=NotifierHealth(
                streaks={
                    "ntfy": NotifierStreak(failures=2, last_reason="the ntfy server answered HTTP 503"),
                    "email": NotifierStreak(failures=5, last_reason="no longer configured"),
                }
            ),
        )

    _saved(data, owing)
    result = _run(cli_runner, data)
    assert result.exit_code == 1, result.output
    lines = result.stdout.splitlines()
    assert "failing passes:   4 in a row (reported)" in lines
    assert "alerting keys:    1" in lines
    assert "notifier health:  ntfy: 2 failed in a row" in lines
    assert [line.split(":", 1)[1].strip()[:40] for line in _problems(result)] == [
        "the last completed pass started 2400 s a",
        "4 pass(es) failed in a row (reported to ",
        "the state file was corrupt and was moved",
        "the ntfy notifier failed 2 delivery(ies)",
    ]
    as_json = _run(cli_runner, data, as_json=True)
    state = _envelope(as_json)["data"]["state"]
    assert state["failing_passes"] == {"consecutive": 4, "since": NOW - 1800, "reported": True}
    assert state["corrupt_notice"] == {
        "moved_to": str(_path(data).with_name("state.json.corrupt-1")),
        "found_at": NOW - 60,
    }
    assert state["notifier_streaks"] == {"ntfy": {"failures": 2, "last_reason": "the ntfy server answered HTTP 503"}}


def test_a_failing_streak_a_later_pass_ended_is_not_reported_as_failing(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The pass that completed saved last_pass_at; the record ending the streak missed the lock.
    data = _data(tmp_path)

    def ended(state: StoredState) -> StoredState:
        return replace(
            _healthy(state), failing_passes=FailingPasses(consecutive=3, since=NOW - 1800, reported=NOW - 1800)
        )

    _saved(data, ended)
    assert _run(cli_runner, data).exit_code == 0


@UNWRITABLE_DIRECTORY_AS_A_USER
@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_state_directory_this_user_may_not_write_is_a_problem_and_exits_1(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    # As serve's user meets a directory someone made read-only: it can read the state, not save it.
    data = _data(tmp_path)
    path = _saved(data)
    path.parent.chmod(0o500)
    try:
        result = _run(cli_runner, data, as_json=as_json)
    finally:
        path.parent.chmod(0o700)
    assert result.exit_code == 1, result.output
    if as_json:
        assert "state-directory-not-writable" in _kinds(result)
        assert _envelope(result)["data"]["state_directory_writable"] is False
    else:
        assert "state directory:  NOT writable" in result.stdout.splitlines()
        assert f"problem:          this user may not create files in the state directory {path.parent}: " in (
            result.stdout
        )
    assert sorted(p.name for p in path.parent.iterdir()) in (["state.json"], ["state.json", "state.json.lock"])


def _read_only_state_run(cli_runner: CliRunner, data: dict[str, Any], *, as_json: bool) -> Result:
    """self-check over a read-only state file."""
    path = _path(data)
    path.chmod(0o400)
    args = ["self-check", "--json"] if as_json else ["self-check"]
    try:
        return cli_runner.invoke(cli_mod.cli, args, obj=_services_with(data, probe_state_access))
    finally:
        path.chmod(0o600)


@UNWRITABLE_FILE_AS_A_USER
@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_read_only_state_file_is_no_problem_as_a_save_replaces_it_through_the_directory(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    # rename(2) asks only the directory, so serve's save replaces a read-only file as any other.
    data = _data(tmp_path)
    _saved(data)
    result = _read_only_state_run(cli_runner, data, as_json=as_json)
    assert result.exit_code == 0, result.output
    if as_json:
        envelope = _envelope(result)
        assert envelope["data"]["problems"] == []
        assert envelope["data"]["state_file_writable"] is False
    else:
        assert (
            "state file write: read-only, which a save does not mind here (serve replaces it through the directory)"
            in result.stdout.splitlines()
        )
        assert _problems(result) == []


# --- the clock repair's ssh --------------------------------------------------------------------

#: A live clock repair: enabled, not a dry run, clock-reset in the kinds. A clock-only repair needs
#: no speaker_service_url; every enabled repair needs a pass deadline that holds its budget.
_LIVE_CLOCK_REPAIR: dict[str, Any] = {"enabled": True, "dry_run": False, "kinds": ["clock-reset"]}
_SSH = "/opt/ssh/bin/ssh"
#: The ssh-keygen beside it, which the speaker shell asks whether a speaker is in known_hosts.
_KEYGEN = "/opt/ssh/bin/ssh-keygen"


def _clock_data(tmp_path: Path, **repair: Any) -> dict[str, Any]:
    return _data(tmp_path, intervals={"pass_deadline_s": 400}, repair={**_LIVE_CLOCK_REPAIR, **repair})


def _with_programs(data: dict[str, Any], programs: Mapping[str, str]) -> Callable[[], AppServices]:
    def services() -> AppServices:
        return dataclasses.replace(_factory(data)(), which=KnownPrograms(programs))

    return services


def test_a_live_clock_repair_whose_ssh_this_user_does_not_find_is_a_problem(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _clock_data(tmp_path)
    _saved(data)
    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_with_programs(data, {}))
    assert result.exit_code == 1, result.output
    (problem,) = _envelope(result)["data"]["problems"]
    assert problem["kind"] == "ssh-missing"
    assert "'ssh'" in problem["message"]


def test_a_live_clock_repair_whose_configured_ssh_is_found_is_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
    # Only the configured program and its ssh-keygen are found: looking up any other name would
    # report it missing.
    data = _clock_data(tmp_path)
    data["watchdog"]["ssh"] = {"binary": _SSH}
    _saved(data)
    result = cli_runner.invoke(
        cli_mod.cli, ["self-check", "--json"], obj=_with_programs(data, {_SSH: _SSH, _KEYGEN: _KEYGEN})
    )
    assert result.exit_code == 0, result.output
    assert _kinds(result) == []


@pytest.mark.parametrize(
    "repair",
    [
        pytest.param({"dry_run": True}, id="dry-run"),
        pytest.param({"kinds": ["account-short"]}, id="kind-off"),
        pytest.param({"enabled": False}, id="disabled"),
    ],
)
def test_a_clock_repair_that_is_not_live_reports_no_missing_ssh(
    cli_runner: CliRunner, tmp_path: Path, repair: dict[str, Any]
) -> None:
    # The same rule decides as the one that builds serve's clock setter: no setter, no ssh needed.
    data = _clock_data(tmp_path, speaker_service_url="http://192.0.2.10:8000", **repair)
    _saved(data)
    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_with_programs(data, {}))
    assert result.exit_code == 0, result.output
    assert _kinds(result) == []


# --- Wi-Fi sampling's ssh -----------------------------------------------------------------------

#: What follows the name of what needs ssh, as the clock repair's problem said it before sampling.
_NO_SSH = "but this user finds no ssh program 'ssh': serve cannot "
_INSTALL_HINT = " (install an ssh client, or name the one to run in [watchdog.ssh] binary)"


def _ssh_data(tmp_path: Path, *, clock: bool, sampling: bool) -> dict[str, Any]:
    repair = _LIVE_CLOCK_REPAIR if clock else {}
    return _data(tmp_path, intervals={"pass_deadline_s": 400}, repair=repair, wifi={"enabled": sampling})


@pytest.mark.parametrize(
    ("clock", "sampling", "said"),
    [
        pytest.param(False, True, f"Wi-Fi sampling is on, {_NO_SSH}sample the speakers' Wi-Fi", id="sampling"),
        pytest.param(True, False, f"the clock repair is live, {_NO_SSH}set a reset clock", id="clock-repair"),
        pytest.param(
            True,
            True,
            f"the clock repair is live and Wi-Fi sampling is on, {_NO_SSH}set a reset clock or sample the "
            "speakers' Wi-Fi",
            id="both",
        ),
    ],
)
def test_ssh_not_found_while_something_runs_it_is_a_problem_naming_what_needs_it(
    cli_runner: CliRunner, tmp_path: Path, *, clock: bool, sampling: bool, said: str
) -> None:
    data = _ssh_data(tmp_path, clock=clock, sampling=sampling)
    _saved(data)
    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_with_programs(data, {}))
    assert result.exit_code == 1, result.output
    (problem,) = _envelope(result)["data"]["problems"]
    assert (problem["kind"], problem["message"]) == ("ssh-missing", said + _INSTALL_HINT)


def test_neither_the_clock_repair_nor_sampling_on_looks_for_no_ssh(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _ssh_data(tmp_path, clock=False, sampling=False)
    _saved(data)
    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_with_programs(data, {}))
    assert result.exit_code == 0, result.output
    assert _kinds(result) == []


def test_sampling_whose_configured_ssh_is_found_is_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
    # Only the configured program and its ssh-keygen are found: looking up any other name would
    # report it missing.
    data = _ssh_data(tmp_path, clock=False, sampling=True)
    data["watchdog"]["ssh"] = {"binary": _SSH}
    _saved(data)
    result = cli_runner.invoke(
        cli_mod.cli, ["self-check", "--json"], obj=_with_programs(data, {_SSH: _SSH, _KEYGEN: _KEYGEN})
    )
    assert result.exit_code == 0, result.output
    assert _kinds(result) == []


#: The logger self-check's warnings come from.
_SELF_CHECK_LOGGER = "soundtouch_watchdog.application.self_check"


@pytest.mark.parametrize("clock", [False, True], ids=["sampling", "sampling-and-clock-repair"])
def test_a_found_ssh_whose_ssh_keygen_is_not_found_is_a_problem_while_sampling_is_on(
    cli_runner: CliRunner, tmp_path: Path, *, clock: bool
) -> None:
    # Without it the speaker shell cannot tell a known speaker: every call is a first contact, and
    # the sampler's probes, which would run side by side, run one at a time. Only sampling pays.
    data = _ssh_data(tmp_path, clock=clock, sampling=True)
    data["watchdog"]["ssh"] = {"binary": _SSH}
    _saved(data)
    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_with_programs(data, {_SSH: _SSH}))
    assert result.exit_code == 1, result.output
    (problem,) = _envelope(result)["data"]["problems"]
    assert (problem["kind"], problem["message"]) == (
        "ssh-missing",
        f"Wi-Fi sampling is on, but this user finds no ssh-keygen program '{_KEYGEN}', the one that goes "
        f"with ssh '{_SSH}': without it every ssh call is a first contact and runs alone under the "
        "process-wide lock, so the sampler reaches the speakers one at a time (install the ssh-keygen of "
        "that ssh client)",
    )


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_found_ssh_whose_ssh_keygen_is_not_found_is_only_a_warning_while_sampling_is_off(
    cli_runner: CliRunner, tmp_path: Path, caplog: pytest.LogCaptureFixture, *, as_json: bool
) -> None:
    # A configuration the release before sampling accepted must not fail install-service now: the
    # clock repair runs its ssh one call at a time, so the first-contact lock never makes it wait.
    data = _ssh_data(tmp_path, clock=True, sampling=False)
    data["watchdog"]["ssh"] = {"binary": _SSH}
    _saved(data)
    args = ["self-check", "--json"] if as_json else ["self-check"]
    with caplog.at_level(logging.WARNING, logger=_SELF_CHECK_LOGGER):
        result = cli_runner.invoke(cli_mod.cli, args, obj=_with_programs(data, {_SSH: _SSH}))
    assert result.exit_code == 0, result.output
    if as_json:
        assert _kinds(result) == []
    else:
        assert _problems(result) == []
        assert result.stdout.splitlines()[-1] == "all good"
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == _SELF_CHECK_LOGGER and record.levelno == logging.WARNING
    ]
    assert warnings == [
        f"the clock repair is live, and this user finds no ssh-keygen program '{_KEYGEN}', the one that goes "
        f"with ssh '{_SSH}': no problem while Wi-Fi sampling is off, as the clock repair runs one ssh call at "
        "a time; with sampling on it is an ssh-missing problem (install the ssh-keygen of that ssh client)"
    ]


# --- the lock -----------------------------------------------------------------------------------


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_lock_another_process_holds_is_reported_and_not_waited_for(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    holder = FileLock(path.with_name("state.json.lock"), fallback_to_soft=False, thread_local=False)
    holder.acquire(timeout=0)
    results: list[Result] = []
    worker = threading.Thread(target=lambda: results.append(_run(cli_runner, data, as_json=as_json)))
    try:
        worker.start()
        worker.join(timeout=JOIN_S)
        waited = worker.is_alive()
    finally:
        # A self-check that waits for the lock is let go here, so the test fails instead of hanging.
        holder.release()
        worker.join(timeout=JOIN_S)
    assert not waited, "self-check waited for the state lock"
    (result,) = results
    assert result.exit_code == 0, result.output
    if as_json:
        assert _envelope(result)["data"]["state_lock"] == "held"
    else:
        assert (
            "state lock:       held by another process (a serve pass or another watchdog command); not waited for"
            in (result.stdout.splitlines())
        )


@UNOPENABLE_LOCK_FILE_AS_A_USER
@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_lock_file_this_user_may_not_open_is_a_problem_and_exits_1(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    # serve, run as this user, could not lock its state either: its own lock raises PermissionError.
    data = _data(tmp_path)
    path = _saved(data)
    lock = path.with_name("state.json.lock")
    # Made here, as any earlier holder would have left it.
    lock.touch()
    lock.chmod(0o000)
    try:
        result = _run(cli_runner, data, as_json=as_json)
    finally:
        lock.chmod(0o600)
    assert result.exit_code == 1, result.output
    if as_json:
        assert _kinds(result) == ["lock-unavailable"]
        assert _envelope(result)["data"]["state_lock"] == "unavailable"
    else:
        lines = result.stdout.splitlines()
        assert "state lock:       this user cannot take it" in lines
        assert _problems(result) == [
            f"problem:          this user cannot make or open the state lock file beside {path}: "
            "serve could not lock its state"
        ]


class _MovedAwayBetweenTheChecks:
    """The real store, with the owner moving the corrupt file away by hand between the snapshot and the lock probe.

    The file is gone right after self-check's snapshot read it, so the lock probe's own check of
    the file finds it missing: the real ``FileStateStore`` raises that, nothing here fakes it.
    """

    def __init__(self, store: StateStore) -> None:
        self._store = store

    @property
    def path(self) -> Path:
        return self._store.path

    def snapshot(self) -> StoredState:
        try:
            return self._store.snapshot()
        finally:
            self._store.path.rename(self._store.path.with_name("state.json.saved"))

    def lock(self, **kwargs: Any) -> AbstractContextManager[None]:
        return self._store.lock(**kwargs)

    def load(self) -> StoredState:
        return self._store.load()

    def save(self, state: StoredState) -> None:
        self._store.save(state)

    def check_path(self) -> None:
        self._store.check_path()


def test_a_corrupt_file_moved_away_during_the_check_keeps_the_corrupt_verdict(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    path.with_name("state.json.lock").unlink(missing_ok=True)
    path.write_bytes(b"{not json")
    result = _run(cli_runner, data, as_json=True, store=_MovedAwayBetweenTheChecks)
    assert result.exit_code == 2, result.output
    envelope = _envelope(result)
    assert (envelope["data"]["verdict"], _kinds(result)) == ("state-unreadable", ["state-corrupt"])
    # The file was gone by the lock probe: the lock is not probed, and neither is writing a file that is not there.
    assert envelope["data"]["state_lock"] == "not-probed"
    assert (envelope["data"]["state_directory_writable"], envelope["data"]["state_file_writable"]) == (None, None)
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json.saved"]


# --- the probe file -----------------------------------------------------------------------------


def _probe_files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".probe"))


def _refusing_removal(_path: Path) -> None:
    raise PermissionError(13, "Access is denied", str(_path))


def _services_with(data: dict[str, Any], probe: Callable[[Path], StateAccess]) -> Callable[[], AppServices]:
    def services() -> AppServices:
        return dataclasses.replace(_factory(data)(), probe_state_access=probe)

    return services


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_probe_file_that_cannot_be_removed_is_a_problem_naming_it(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    # A removal the system refuses (an immutable attribute, a read-only remount) leaves the file.
    data = _data(tmp_path)
    path = _saved(data)

    def stuck(state: Path) -> StateAccess:
        return probe_state_access(state, seams=ProbeSeams(remove=_refusing_removal))

    args = ["self-check", "--json"] if as_json else ["self-check"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_services_with(data, stuck))
    assert result.exit_code == 1, result.output
    (left,) = _probe_files(path.parent)
    message = f"self-check could not remove its probe file {path.parent / left}: the next self-check tries again"
    if as_json:
        assert _envelope(result)["data"]["problems"] == [{"kind": "probe-file-left", "message": message}]
        assert _envelope(result)["data"]["state_directory_writable"] is True
    else:
        assert _problems(result) == [f"problem:          {message}"]


#: The wall clock a probe judges a leftover's age by, in the tests that drive it.
PROBED_AT = 1_790_519_000.0


def _earlier_probe(directory: Path, *, age_s: float) -> Path:
    """A probe file another self-check made ``age_s`` before :data:`PROBED_AT`."""
    handle, name = tempfile.mkstemp(dir=directory, prefix=".state.json.self-check.", suffix=".probe")
    os.close(handle)
    os.utime(name, (PROBED_AT - age_s, PROBED_AT - age_s))
    return Path(name)


def test_the_next_self_check_removes_a_probe_file_an_earlier_one_left(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    _earlier_probe(path.parent, age_s=3600)
    # Not ours to remove: only self-check's own probe name is swept.
    (path.parent / ".state.json.self-check.keep").write_bytes(b"")
    (path.parent / "notes.probe").write_bytes(b"")

    def probe(state: Path) -> StateAccess:
        return probe_state_access(state, seams=ProbeSeams(now=lambda: PROBED_AT))

    result = cli_runner.invoke(cli_mod.cli, ["self-check"], obj=_services_with(data, probe))
    assert result.exit_code == 0, result.output
    assert _probe_files(path.parent) == ["notes.probe"]
    assert (path.parent / ".state.json.self-check.keep").exists()


# 5 s: a probe file a virus scanner held for some seconds, which a bound of none would sweep.
@pytest.mark.parametrize(
    "age_s", [0.0, 5.0, LEFTOVER_PROBE_AGE_S - 1], ids=["just-made", "held-a-while", "inside-the-bound"]
)
def test_a_probe_file_another_self_check_may_still_hold_is_neither_removed_nor_reported(
    cli_runner: CliRunner, tmp_path: Path, age_s: float
) -> None:
    # Two self-checks overlapping: removing the other's live probe would pull it from under it,
    # and reporting it as left would be wrong, since it is gone a moment later.
    data = _data(tmp_path)
    path = _saved(data)
    live = _earlier_probe(path.parent, age_s=age_s)
    asked: list[Path] = []

    def recording_removal(probe: Path) -> None:
        asked.append(probe)
        probe.unlink()

    def probe(state: Path) -> StateAccess:
        return probe_state_access(state, seams=ProbeSeams(remove=recording_removal, now=lambda: PROBED_AT))

    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_services_with(data, probe))
    assert result.exit_code == 0, result.output
    assert _kinds(result) == []
    assert live not in asked
    assert _probe_files(path.parent) == [live.name]


@pytest.mark.parametrize("age_s", [LEFTOVER_PROBE_AGE_S + 1, 3600.0], ids=["past-the-bound", "an-hour"])
def test_a_probe_file_older_than_the_bound_is_left_over_removed_and_if_it_cannot_be_reported(
    cli_runner: CliRunner, tmp_path: Path, age_s: float
) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    removable = _earlier_probe(path.parent, age_s=age_s)
    stuck = _earlier_probe(path.parent, age_s=age_s)

    def refusing_the_stuck_one(probe: Path) -> None:
        if probe == stuck:
            _refusing_removal(probe)
        probe.unlink()

    def probe(state: Path) -> StateAccess:
        return probe_state_access(state, seams=ProbeSeams(remove=refusing_the_stuck_one, now=lambda: PROBED_AT))

    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_services_with(data, probe))
    assert result.exit_code == 1, result.output
    message = f"self-check could not remove its probe file {stuck}: the next self-check tries again"
    assert _envelope(result)["data"]["problems"] == [{"kind": "probe-file-left", "message": message}]
    assert not removable.exists()
    assert _probe_files(path.parent) == [stuck.name]


# --- refusals (78) and an unreadable state (2) --------------------------------------------------


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_missing_state_file_exits_78_naming_the_path_and_serve(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    path = _path(data)
    result = _run(cli_runner, data, as_json=as_json)
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert str(path) in error
    assert "only `serve` creates it (is this the user serve runs as?)" in error
    # Nothing was made: no directory, no lock file.
    assert not path.parent.exists()
    if as_json:
        envelope = _envelope(result)
        # Its own kind: install-service accepts exactly this refusal as "serve has not run yet".
        assert (envelope["ok"], envelope["data"]["verdict"], _kinds(result)) == (False, "config", ["state-missing"])
        assert (envelope["data"]["state_lock"], envelope["data"]["state"]) == (None, None)
    else:
        assert result.stdout.splitlines()[0] == f"state file:       {path}"


#: How a state path a file system refuses as a name (EINVAL) is refused.
_REFUSED_NAME_LINE = (
    "Error: the state file {path} has a name this system refuses (a control character, or a character its file "
    "system does not allow): point the [watchdog.state] directory at a plain path"
)
_MISSING_LINE = "Error: no state file at {path}: only `serve` creates it (is this the user serve runs as?)"


def _name_refused(path: Path) -> os.stat_result:
    # What stat raises on a file system that refuses a character in a name (vfat, a network share).
    raise OSError(errno.EINVAL, "Invalid argument", str(path))


def test_a_control_character_in_the_state_path_is_stripped_from_the_error_line(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path, state={"directory": str(tmp_path / f"st{_OSC}ate")})
    result = _run(cli_runner, data)
    assert result.exit_code == 78, result.output
    assert "\x1b" not in result.stderr
    assert "\x1b" not in result.stdout
    clean = tmp_path / "st]0;xate" / "state.json"
    # Looked up for real: the system finds nothing there.
    assert _errors(result) == [_MISSING_LINE.format(path=clean)]


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_state_path_the_system_refuses_as_a_name_exits_78_stripped(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    # A file system's refusal of the name (EINVAL), met here through the store's stat.
    data = _data(tmp_path, state={"directory": str(tmp_path / f"st{_OSC}ate")})

    def refusing_the_name(opened: StateStore) -> StateStore:
        return FileStateStore(opened.path, clock=FixedClock(NOW), create=False, seams=StoreSeams(stat=_name_refused))

    result = _run(cli_runner, data, as_json=as_json, store=refusing_the_name)
    assert result.exit_code == 78, result.output
    # JSON escapes the control character rather than dropping it: no raw ESC on either stream.
    assert "\x1b" not in result.stderr
    assert "\x1b" not in result.stdout
    assert _errors(result) == [_REFUSED_NAME_LINE.format(path=tmp_path / "st]0;xate" / "state.json")]
    if as_json:
        envelope = _envelope(result)
        assert (envelope["data"]["verdict"], _kinds(result)) == ("config", ["state-refused"])
    assert not (tmp_path / f"st{_OSC}ate").exists()


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_corrupt_state_file_exits_2_and_is_left_byte_for_byte(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    path.write_bytes(b"{not json")
    result = _run(cli_runner, data, as_json=as_json)
    assert result.exit_code == 2, result.output
    (error,) = _errors(result)
    assert error == f"Error: the state file {path} is corrupt: `serve` moves it aside on its next pass and starts over"
    assert path.read_bytes() == b"{not json"
    assert sorted({p.name for p in path.parent.iterdir()} - {"state.json.lock"}) == ["state.json"]
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["data"]["verdict"], _kinds(result)) == (
            False,
            "state-unreadable",
            ["state-corrupt"],
        )
        # The rest was still checked: the lock and the rights do not depend on the contents.
        assert (envelope["data"]["state_lock"], envelope["data"]["state_directory_writable"]) == ("free", True)


def test_a_state_file_another_user_owns_exits_78_before_anything_else_is_checked(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    path.with_name("state.json.lock").unlink(missing_ok=True)

    def as_another_user(store: StateStore) -> StateStore:
        return FileStateStore(store.path, clock=FixedClock(NOW), create=False, user=own_user()[0] + 1)

    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_factory(data, store=as_another_user))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "run it as that user (the user serve runs as), never through sudo" in error
    assert _kinds(result) == ["state-refused"]
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json"]


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not search: POSIX modes, and root searches any directory",
)
def test_a_state_directory_this_user_may_not_reach_exits_78(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    path.with_name("state.json.lock").unlink(missing_ok=True)
    path.parent.chmod(0o000)
    try:
        result = _run(cli_runner, data)
    finally:
        path.parent.chmod(0o700)
    assert result.exit_code == 78, result.output
    assert _errors(result) == [
        f"Error: the user running this command may not read the state file {path} (permission denied): "
        "run it as the user serve runs as, never through sudo"
    ]
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json"]


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_state_path_that_is_a_directory_exits_78_naming_it(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    path = _path(data)
    path.mkdir(parents=True)
    result = _run(cli_runner, data, as_json=as_json)
    assert result.exit_code == 78, result.output
    assert _errors(result) == [
        f"Error: the state file {path} is a directory, not a file: move it out of the way, and serve "
        "creates the state file there"
    ]
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json"]
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["data"]["verdict"], _kinds(result)) == (False, "config", ["state-refused"])


def test_every_problem_of_a_refused_configuration_is_one_error_line_and_all_are_in_the_envelope(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path, clock_tolerance_s=1, state={"directory": "relative/state"})
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 78, result.output
    errors = _errors(result)
    assert [("watchdog.clock_tolerance_s" in e, "watchdog.state.directory" in e) for e in errors] == [
        (True, False),
        (False, True),
    ]
    lines = [error.removeprefix("Error: ") for error in errors]
    assert _envelope(result)["error"] == {
        "kind": "config",
        "message": "; ".join(lines),
        "problems": [{"kind": "config", "message": line} for line in lines],
    }


def test_without_a_service_url_it_refuses_with_78_and_a_json_envelope(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, service_url="")
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 78
    assert _envelope(result)["error"]["kind"] == "config"


def test_a_crash_of_the_check_itself_exits_2_with_an_internal_envelope(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    _saved(data)

    def boom(_path: Path) -> Any:
        raise RuntimeError("boom")

    def services() -> AppServices:
        return dataclasses.replace(_factory(data)(), probe_state_access=boom)

    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=services)
    assert result.exit_code == 2
    assert _errors(result) == ["Error: RuntimeError: boom"]
    assert _envelope(result)["error"] == {
        "kind": "internal",
        "message": "RuntimeError: boom",
        "problems": [{"kind": "internal", "message": "RuntimeError: boom"}],
    }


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
    cli_runner: CliRunner, tmp_path: Path, shape: str, says: str
) -> None:
    data = _data(tmp_path)
    _never_usable(tmp_path, data, shape)
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert says in error
    assert _kinds(result) == ["state-refused"]


def test_the_report_s_default_account_ending_is_the_settings_default() -> None:
    # One default for every width the report may be built without: a changed default in the
    # settings moves the report's too, so no default is typed twice.
    config = SelfCheckConfig(
        notifiers=(),
        health_notifiers=(),
        heartbeat=False,
        site_pass_s=600,
        stale_after_site_intervals=3,
        no_notifier="",
        sends_nothing=False,
        sends_nothing_message="",
        latch_words=latch_words(()),
    )
    assert AlertSettings().account_ending_chars == ACCOUNT_ENDING_CHARS
    assert config.account_ending_chars == ACCOUNT_ENDING_CHARS
    assert AccountRepairState().ending_width == ACCOUNT_ENDING_CHARS


# --- the short repair's presence history -----------------------------------------------------------

#: The short repair listed, a dry run: every pass then keeps each speaker's presence.
_DRY_SHORT = {
    "intervals": {"pass_deadline_s": 450},
    "repair": {
        "enabled": True,
        "kinds": ["account-short", "short"],
        "speaker_service_url": "http://192.0.2.10:8000",
    },
}
_DRY_ACCOUNT = {
    "intervals": {"pass_deadline_s": 450},
    "repair": {"enabled": True, "kinds": ["account-short"], "speaker_service_url": "http://192.0.2.10:8000"},
}


def _whole_site() -> FakeSite:
    # The account's two speakers with a whole copy: a clean pass takes their last-known-goods.
    whole = account_site()
    for ip in whole.speakers:
        whole.stored[ip] = stored_body(orion_rows())
    return whole


def _passes_at(path: Path, data: dict[str, Any], *at: int, site: FakeSite | None = None) -> None:
    """Regular passes over ``site`` (:func:`_whole_site` by default) at ``at``, as serve runs them."""
    settings = load_watchdog_settings(data)
    served = _whole_site() if site is None else site
    for when in at:
        store = FileStateStore(path, clock=FixedClock(when), create=False)
        opener = site_opener(transport=served.transport(), clock=FixedClock(when))
        with opener(settings) as access:
            run_pass(access, store, kind=PassKind.SITE, config=pass_config(settings, notifiers=("ntfy",)))


def _reachable(site: FakeSite, *, reachable: bool) -> FakeSite:
    for speaker in site.speakers.values():
        speaker.reachable = reachable
    return site


def _seen_holding(state: StoredState) -> StoredState:
    # What the short repair's passes left while it was listed: each speaker held button 3.
    with_speakers = _with_speakers(3)(state)
    seen = Presence({3: SlotHeld(NOW - 300, matched=True)}, NOW - 900)
    presence = dict.fromkeys(with_speakers.watch.baselines, seen)
    return replace(with_speakers, account_repairs=replace(with_speakers.account_repairs, presence=presence))


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_without_short_listed_a_presence_the_file_still_holds_changes_no_byte_of_the_report(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    # A state the short repair left before it was unlisted, read before the next pass clears it:
    # self-check prints what it printed for the same config before presence existed.
    data = _data(tmp_path, **_DRY_ACCOUNT)
    _saved(data, _with_speakers(3))
    without = _run(cli_runner, data, as_json=as_json)
    _saved(data, _seen_holding)
    held = _run(cli_runner, data, as_json=as_json)
    assert held.exit_code == without.exit_code == 0, held.output
    assert held.stdout == without.stdout
    if as_json:
        state = _envelope(held)["data"]["state"]
        assert list(state) == [
            "last_pass_at",
            "last_pass_age_s",
            "last_pass_stale",
            "failing_passes",
            "corrupt_notice",
            "alerting_keys",
            "notifier_streaks",
            "account_repair",
        ]
    else:
        assert held.stdout.splitlines()[4:] == [
            "repair:           account-short dry run",
            "state lock:       free",
            "state directory:  this user may create files",
            "state file write: this user may write it",
            "last pass:        2026-09-27 16:20 CEST, 300 s ago (site interval 600 s)",
            "failing passes:   0",
            "corrupt notice:   none",
            "alerting keys:    0",
            "notifier health:  no notifier failing",
            "repair latch:     none",
            "repair running:   none",
            "repair pending:   none",
            "all good",
        ]


#: What every ``peer restore`` line says it is about: the restore from peers handles only this loss.
_LOST_BOTH = "(a button lost from the speaker and its copy)"
_NEVER_HELD = "never seen holding a button: not answering as itself, radio source not READY, wedged, or no preset held"


def _presence_lines(result: Result) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith(("short presence:", "peer restore:"))]


def _not_restorable(**counts: int) -> dict[str, int]:
    every = {"no-peer": 0, "never-held": 0, "set-differed": 0, "peer-missed-pass": 0}
    return {**every, **{cause.replace("_", "-"): count for cause, count in counts.items()}}


def test_short_listed_before_any_pass_kept_presence_says_none_yet_and_is_no_problem(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # Right after short is listed: the last pass is an earlier serve's, which kept no presence.
    data = _data(tmp_path, **_DRY_SHORT)
    _saved(data, _with_speakers(3))
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _presence_lines(result) == [
        "short presence:   none kept yet: serve keeps it from its first pass after a start with short listed"
    ]
    assert _problems(result) == []
    as_json = _run(cli_runner, data, as_json=True)
    assert as_json.exit_code == 0, as_json.output
    assert _envelope(as_json)["data"]["state"]["short_presence"] == {
        "kept": False,
        "speakers": 3,
        "seen_holding": 0,
        "restorable": 0,
        "not_restorable": _not_restorable(no_peer=3),
        "answering": 0,
        "answering_since": None,
        "last_held_at": None,
    }


def test_short_listed_after_passes_counts_the_speakers_seen_holding_and_restorable_from_peers(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # The presence as two of serve's own passes keep it, both speakers holding the same set.
    data = _data(tmp_path, **_DRY_SHORT)
    path = _saved(data, lambda state: state)
    _passes_at(path, data, NOW - 900, NOW - 300)
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _presence_lines(result) == [
        "short presence:   2 of 2 speakers seen holding a button, last 2026-09-27 16:20 CEST; 2 answering since "
        "2026-09-27 16:10 CEST",
        f"peer restore:     possible for 2 of 2 speakers now {_LOST_BOTH}",
    ]
    as_json = _run(cli_runner, data, as_json=True)
    assert as_json.exit_code == 0, as_json.output
    assert _envelope(as_json)["data"]["state"]["short_presence"] == {
        "kept": True,
        "speakers": 2,
        "seen_holding": 2,
        "restorable": 2,
        "not_restorable": _not_restorable(),
        "answering": 2,
        "answering_since": NOW - 900,
        "last_held_at": NOW - 300,
    }


def test_answering_since_is_the_newest_run_start_the_restore_from_peers_binds_on(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # The peer missed the middle pass, so its run starts again at the last one: the line shows
    # that start, not the target's older one, since every peer must have answered since.
    data = _data(tmp_path, **_DRY_SHORT)
    path = _saved(data, lambda state: state)
    site = _whole_site()
    _passes_at(path, data, NOW - 900, site=site)
    site.speakers[PEER.ip].reachable = False
    _passes_at(path, data, NOW - 600, site=site)
    site.speakers[PEER.ip].reachable = True
    _passes_at(path, data, NOW - 300, site=site)
    result = _run(cli_runner, data)
    assert _presence_lines(result)[0] == (
        "short presence:   2 of 2 speakers seen holding a button, last 2026-09-27 16:20 CEST; 2 answering since "
        "2026-09-27 16:20 CEST"
    )
    presence = _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]["short_presence"]
    assert (presence["answering"], presence["answering_since"]) == (2, NOW - 300)


def _every_speaker_unreachable(path: Path, data: dict[str, Any]) -> None:
    # A pass without short listed takes the last-known-goods; the passes with it read nobody.
    _passes_at(path, {**data, "watchdog": {**data["watchdog"], **_DRY_ACCOUNT}}, NOW - 1500)
    _passes_at(path, data, NOW - 900, NOW - 300, site=_reachable(_whole_site(), reachable=False))


def _holding_no_preset(path: Path, data: dict[str, Any]) -> None:
    site = _whole_site()
    for speaker in site.speakers.values():
        speaker.presets = presets_body(())
    _passes_at(path, data, NOW - 900, NOW - 300, site=site)


def _one_speaker(path: Path, data: dict[str, Any]) -> None:
    site = _whole_site()
    del site.speakers[PEER.ip]
    _passes_at(path, data, NOW - 900, NOW - 300, site=site)


def _sets_differ(path: Path, data: dict[str, Any]) -> None:
    site = _whole_site()
    site.speakers[PEER.ip].presets = presets_body(SIX[:5])
    _passes_at(path, data, NOW - 900, NOW - 300, site=site)


def _peer_missed_a_pass(path: Path, data: dict[str, Any]) -> None:
    # Both held the same set; then the target holds no preset any more and the peer misses the
    # pass: the target's buttons were last held before a pass its peer missed.
    site = _whole_site()
    _passes_at(path, data, NOW - 900, site=site)
    site.speakers[TARGET.ip].presets = presets_body(())
    site.speakers[PEER.ip].reachable = False
    _passes_at(path, data, NOW - 300, site=site)


@pytest.mark.parametrize(
    ("passes", "lines", "presence"),
    [
        pytest.param(
            _every_speaker_unreachable,
            [
                "short presence:   0 of 2 speakers seen holding a button; none answering",
                f"peer restore:     possible for 0 of 2 speakers now {_LOST_BOTH}; not for 2: {_NEVER_HELD}",
            ],
            {"seen_holding": 0, "restorable": 0, "not_restorable": _not_restorable(never_held=2)},
            id="every-speaker-unreachable",
        ),
        pytest.param(
            _holding_no_preset,
            [
                "short presence:   0 of 2 speakers seen holding a button; 2 answering since 2026-09-27 16:10 CEST",
                f"peer restore:     possible for 0 of 2 speakers now {_LOST_BOTH}; not for 2: {_NEVER_HELD}",
            ],
            {"seen_holding": 0, "restorable": 0, "not_restorable": _not_restorable(never_held=2)},
            id="holding-no-preset",
        ),
        pytest.param(
            _one_speaker,
            [
                "short presence:   1 of 1 speakers seen holding a button, last 2026-09-27 16:20 CEST; 1 answering "
                "since 2026-09-27 16:10 CEST",
                f"peer restore:     possible for 0 of 1 speakers now {_LOST_BOTH}; not for 1: no other speaker "
                "known on its account",
            ],
            {"seen_holding": 1, "restorable": 0, "not_restorable": _not_restorable(no_peer=1)},
            id="one-speaker",
        ),
        pytest.param(
            _sets_differ,
            [
                "short presence:   2 of 2 speakers seen holding a button, last 2026-09-27 16:20 CEST; 2 answering "
                "since 2026-09-27 16:10 CEST",
                f"peer restore:     possible for 0 of 2 speakers now {_LOST_BOTH}; not for 2: last held its "
                "buttons in a set unlike the other speakers'",
            ],
            {"seen_holding": 2, "restorable": 0, "not_restorable": _not_restorable(set_differed=2)},
            id="sets-differ",
        ),
        pytest.param(
            _peer_missed_a_pass,
            [
                "short presence:   2 of 2 speakers seen holding a button, last 2026-09-27 16:10 CEST; 1 answering "
                "since 2026-09-27 16:10 CEST",
                f"peer restore:     possible for 1 of 2 speakers now {_LOST_BOTH}; not for 1: another speaker of "
                "its account missed a pass since it last held a button",
            ],
            {"seen_holding": 2, "restorable": 1, "not_restorable": _not_restorable(peer_missed_pass=1)},
            id="peer-missed-a-pass",
        ),
    ],
)
def test_short_presence_is_information_that_names_its_causes_and_never_a_problem(
    cli_runner: CliRunner,
    tmp_path: Path,
    passes: Callable[[Path, dict[str, Any]], None],
    lines: list[str],
    presence: dict[str, Any],
) -> None:
    # Whatever serve's own passes kept, self-check exits 0 for it: a site condition the restore
    # from peers cannot use is shown with its cause, never reported as a problem, so
    # install-service, --wait and the updater cannot fail an install over it.
    data = _data(tmp_path, **_DRY_SHORT)
    passes(_saved(data, lambda state: state), data)
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _problems(result) == []
    assert _presence_lines(result) == lines
    as_json = _run(cli_runner, data, as_json=True)
    assert as_json.exit_code == 0, as_json.output
    assert _kinds(as_json) == []
    kept = _envelope(as_json)["data"]["state"]["short_presence"]
    assert {key: kept[key] for key in presence} == presence


# --- a registry the passes judged is the site's, never the install's ---------------------------


def _registry_unreadable(site: FakeSite) -> FakeSite:
    site.registry = None
    return site


def _registry_empty(site: FakeSite) -> FakeSite:
    site.registry = b'{"bmx_services": []}'
    return site


@pytest.mark.parametrize(
    ("broken", "kind"),
    [(_registry_unreadable, FindingKind.REGISTRY_UNREADABLE), (_registry_empty, FindingKind.REGISTRY_ENTRY_MISSING)],
    ids=["unreadable", "entries-missing"],
)
def test_a_registry_fault_serve_s_passes_hold_at_its_threshold_is_no_self_check_problem(
    cli_runner: CliRunner, tmp_path: Path, broken: Callable[[FakeSite], FakeSite], kind: FindingKind
) -> None:
    # A registry the service breaks is a site condition no release changes. install-service counts
    # self-check's problems after serve's first pass, and the daily updater rolls back a failed
    # install-service, so such a fault must stay an alert and never become a problem here.
    data = _data(tmp_path)
    path = _saved(data, lambda state: state)
    _passes_at(path, data, NOW - 1500, NOW - 900, NOW - 300, site=broken(_whole_site()))
    store = FileStateStore(path, clock=FixedClock(NOW), create=False)
    with store.lock():
        streak = store.load().watch.keys[AlertKey(kind, "service")].streak
    assert streak == 3
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _problems(result) == []
    as_json = _run(cli_runner, data, as_json=True)
    assert as_json.exit_code == 0, as_json.output
    assert _kinds(as_json) == []


# --- a damaged Wi-Fi sample database moved aside ----------------------------------------------


def test_an_undelivered_database_notice_is_its_own_problem_naming_the_moved_database(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    moved = _path(data).with_name("watchdog.sqlite.corrupt-1")
    _saved(data, lambda state: replace(_healthy(state), db_corrupt_notice=CorruptNotice(moved, found_at=NOW - 60)))
    result = _run(cli_runner, data)
    assert result.exit_code == 1, result.output
    assert [line.split(":", 1)[1].strip() for line in _problems(result)] == [
        f"the Wi-Fi sample database was corrupt and was moved aside to {moved} with its -wal and -shm "
        "files; no message has reported it yet"
    ]
    assert f"Wi-Fi database:   moved aside to {moved}, not yet reported" in result.stdout.splitlines()
    as_json = _run(cli_runner, data, as_json=True)
    assert _kinds(as_json) == ["db-corrupt-not-reported"]
    state = _envelope(as_json)["data"]["state"]
    assert state["db_corrupt_notice"] == {"moved_to": str(moved), "found_at": NOW - 60}
    assert state["corrupt_notice"] is None


def test_no_database_notice_prints_no_database_key_or_line(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    _saved(data)
    assert "Wi-Fi database" not in _run(cli_runner, data).stdout
    assert "db_corrupt_notice" not in _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]


# --- the settings changed at run time ---------------------------------------------------------


def _settings_path(data: dict[str, Any]) -> Path:
    return _path(data).with_name("settings.json")


def _changed_line(result: Result) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith("changed settings:")]


def test_changed_settings_are_named_and_are_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data)
    store = SettingsFile(path, clock=FixedClock(NOW))
    store.change("messages.ntfy.start", "always")
    store.change("wifi.report_at", "08:15")
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _changed_line(result) == ["changed settings: messages.ntfy.start, wifi.report_at"]
    as_json = _run(cli_runner, data, as_json=True)
    assert _kinds(as_json) == []
    assert _envelope(as_json)["data"]["changed_settings"] == {
        "ids": ["messages.ntfy.start", "wifi.report_at"],
        "ignored": 0,
        "problem": None,
        "repairs_paused": [],
        "sends_nothing": False,
    }


@pytest.mark.parametrize(
    ("text", "shown", "record"),
    [
        (
            "{",
            "the settings file is damaged: the configuration holds",
            {"ids": [], "ignored": 0, "problem": "damaged"},
        ),
        (
            '{"format": 2, "settings": {}}',
            "a newer version wrote the settings file: the configuration holds",
            {"ids": [], "ignored": 0, "problem": "newer"},
        ),
        (
            '{"format": 1, "settings": {"later.setting": 1}}',
            "1 ignored, which this version does not know or accept",
            {"ids": [], "ignored": 1, "problem": None},
        ),
        (
            '{"format": 1, "settings": {"later.setting": 1, "messages.updates": "always"}}',
            "messages.updates; 1 ignored, which this version does not know or accept",
            {"ids": ["messages.updates"], "ignored": 1, "problem": None},
        ),
    ],
)
def test_a_settings_file_that_does_not_hold_is_told_and_is_no_problem(
    cli_runner: CliRunner, tmp_path: Path, text: str, shown: str, record: dict[str, Any]
) -> None:
    """A problem would exit 1, and the updater would roll a sound release back over it."""
    data = _data(tmp_path)
    _saved(data)
    _settings_path(data).write_text(text, encoding="utf-8")
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _changed_line(result) == [f"changed settings: {shown}"]
    as_json = _run(cli_runner, data, as_json=True)
    assert as_json.exit_code == 0, as_json.output
    nothing_else: dict[str, Any] = {"repairs_paused": [], "sends_nothing": False}
    assert _envelope(as_json)["data"]["changed_settings"] == record | nothing_else
    assert _settings_path(data).read_text(encoding="utf-8") == text


def test_a_settings_file_this_user_cannot_read_is_told_and_is_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    _saved(data)
    _settings_path(data).mkdir()
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _changed_line(result) == ["changed settings: this user cannot read them"]
    as_json = _run(cli_runner, data, as_json=True)
    assert _envelope(as_json)["data"]["changed_settings"]["problem"] == "unreadable"


def _changed(data: dict[str, Any], changes: Mapping[str, str | list[str]]) -> None:
    store = SettingsFile(_path(data), clock=FixedClock(NOW))
    for setting_id, value in changes.items():
        store.change(setting_id, value)


def _line_of(result: Result, label: str) -> str:
    (line,) = [line for line in result.stdout.splitlines() if line.startswith(f"{label}:")]
    return line.removeprefix(f"{label}:").strip()


def _ntfy(state: StoredState, *, failures: int) -> StoredState:
    streak = NotifierStreak(failures=failures, last_reason="HTTP 500")
    return replace(_healthy(state), notifier_health=NotifierHealth(streaks={"ntfy": streak}))


#: Every level of ntfy that a change may set, at ``never``.
NTFY_NEVER = {f"messages.ntfy.{key}": "never" for key in ALL_OFF}


def _repairing(tmp_path: Path, *kinds: str) -> dict[str, Any]:
    repair = {
        "enabled": True,
        "dry_run": True,
        "repair_budget_s": 400,
        "kinds": list(kinds),
        "speaker_service_url": "http://192.0.2.10:8000",
    }
    return _data(tmp_path, repair=repair, intervals={"site_pass_s": 3600, "pass_deadline_s": 900})


def test_a_repair_a_change_pauses_is_shown_as_paused_and_is_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _repairing(tmp_path, "clock-reset", "account-short", "short", "wedged")
    _saved(data)
    before = _envelope(_run(cli_runner, data, as_json=True))["data"]
    assert before["changed_settings"]["repairs_paused"] == []
    assert before["state"]["short_presence"] is not None

    _changed(data, {"messages.ntfy.muted_kinds": ["account-short"]})
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _line_of(result, "repair") == (
        "clock-reset dry run, wedged dry run; paused by a changed setting: account-short, short"
    )
    after = _run(cli_runner, data, as_json=True)
    assert after.exit_code == 0, after.output
    told = _envelope(after)["data"]
    assert told["repair_modes"] == {"clock-reset": "dry-run", "wedged": "dry-run"}
    assert told["changed_settings"]["repairs_paused"] == ["account-short", "short"]
    # serve keeps no presence while short is paused, so there is nothing to say about it.
    assert "short_presence" not in told["state"]


def test_a_change_that_pauses_the_only_repair_does_not_read_as_off(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _repairing(tmp_path, "wedged")
    _saved(data)
    _changed(data, {"messages.ntfy.repairs": "never"})
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _line_of(result, "repair") == "paused by a changed setting: wedged"


def test_levels_a_change_set_to_never_are_told_and_are_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    _saved(data, partial(_ntfy, failures=9))
    _changed(data, NTFY_NEVER)
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert _line_of(result, "changed settings").endswith("; every message is switched off, so serve sends nothing")
    as_json = _run(cli_runner, data, as_json=True)
    assert as_json.exit_code == 0, as_json.output
    told = _envelope(as_json)["data"]
    assert told["changed_settings"]["sends_nothing"] is True
    assert told["state"]["notifier_streaks"] == {}


def test_a_change_that_switches_a_message_on_is_judged_as_serve_runs(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, messages={"ntfy": ALL_OFF})
    _saved(data)
    _changed(data, {"messages.updates": "never"})
    assert _kinds(_run(cli_runner, data, as_json=True)) == ["sends-nothing"]
    _changed(data, {"messages.ntfy.alerts": "always"})
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 0, result.output
    assert _kinds(result) == []

    # Switched on and failing: a real fault, whoever switched it on.
    _saved(data, partial(_ntfy, failures=9))
    failing = _run(cli_runner, data, as_json=True)
    assert failing.exit_code == 1, failing.output
    assert _kinds(failing) == ["notifier-failing"]


@pytest.mark.parametrize("spoil", ["damaged", "newer", "unreadable"])
def test_changes_that_cannot_be_read_leave_the_files_alone_to_be_judged(
    cli_runner: CliRunner, tmp_path: Path, spoil: str
) -> None:
    data = _data(tmp_path, messages={"ntfy": ALL_OFF})
    _saved(data)
    path = _settings_path(data)
    changes = '"settings": {"messages.ntfy.alerts": "always"}}'
    if spoil == "unreadable":
        path.mkdir()
    else:
        path.write_text(("{" if spoil == "damaged" else '{"format": 2, ') + changes, encoding="utf-8")
    assert _kinds(_run(cli_runner, data, as_json=True)) == ["sends-nothing"]


def test_an_undelivered_settings_notice_is_shown_and_is_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    moved = _settings_path(data).with_name("settings.json.corrupt-1")
    _saved(
        data, lambda state: replace(_healthy(state), settings_corrupt_notice=CorruptNotice(moved, found_at=NOW - 60))
    )
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert f"settings file:    moved aside to {moved}, not yet reported" in result.stdout.splitlines()
    state = _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]
    assert state["settings_corrupt_notice"] == {"moved_to": str(moved), "found_at": NOW - 60}
