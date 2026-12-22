"""``repair-reset``: the latch cleared under the state lock, every repair record kept.

The application runs against the real file store with a recording deadline; the command runs end
to end through the testing composition, whose deadline timer never fires by itself. A lock "another
process" holds is the real store's own lock taken in a helper thread, or a second ``FileLock`` on
the lock file (``HeldElsewhere``): the OS treats either as another holder.
"""

from __future__ import annotations

import dataclasses
import getpass
import json
import logging
import threading
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import rich_click as click
from click import exceptions as click_exceptions
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.cli.state_file import ErrorKind, StateCommand, refuse_state, state_error_refusal
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, pass_budget, state_file
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    OTHER_ACCOUNT,
    PEER,
    SIX,
    TARGET,
    account_plan,
)
from soundtouch_watchdog.adapters.memory.serve import RecordingTimers, refuse_exit
from soundtouch_watchdog.adapters.memory.site import FakeClock, FixedClock
from soundtouch_watchdog.adapters.memory.state import HeldElsewhere
from soundtouch_watchdog.adapters.memory.user import NamelessLogin
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.adapters.user_name import who_runs
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.repair_reset import ResetConfig, ResetRequest, run_repair_reset
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairPolicy,
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    OpenRepair,
    RepairLatch,
)
from soundtouch_watchdog.domain.account_report import SPREAD_BY_HAND
from soundtouch_watchdog.domain.errors import (
    StateFileCorruptError,
    StateFileMissingError,
    StateLockBusyError,
    StateLockWaitStoppedError,
)
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.repair_types import RefusalReason, RepairResult
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.ports import StateStore, WhoRuns

NOW = 1_790_519_120
#: How long a test waits for a command it ran in a thread; never the behaviour under test.
JOIN_S = 20.0
#: How long a command that waits for the lock is given to show it waits.
WAITING_S = 1.0
LATCH = RepairLatch(since=NOW - 600, reason=LatchReason.SPREAD, detail="account ...0001, preset repair spread")
WINDOW_S = 6 * 3600


def _data(tmp_path: Path) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "alerts": {"timezone": "Europe/Vienna"},
            "state": {"directory": str(tmp_path / "state")},
        }
    }


def _settings(data: dict[str, Any]) -> WatchdogSettings:
    return load_watchdog_settings(data)


def _store(data: dict[str, Any], *, create: bool = False) -> FileStateStore:
    return FileStateStore(state_file(_settings(data).state), clock=FixedClock(NOW), create=create)


def _saved(data: dict[str, Any], repairs: AccountRepairs) -> Path:
    store = _store(data, create=True)
    with store.lock():
        store.save(replace(store.load(), account_repairs=repairs))
    return store.path


def _repairs(data: dict[str, Any]) -> AccountRepairs:
    store = _store(data)
    with store.lock():
        return store.load().account_repairs


def _pending() -> AccountRepairRecord:
    # A repair of the other account still waiting for its peer to be judged.
    return AccountRepairRecord(
        at=NOW - 900,
        result=RepairResult.NOT_VERIFIED,
        target=TARGET.device_id,
        writes=(),
        before={TARGET.device_id: SIX, PEER.device_id: SIX},
        after={TARGET.device_id: SIX},
        pending_verify=(PEER.device_id,),
        detail="adopted button 3",
    )


def _running() -> AccountRepairs:
    return AccountRepairs.empty().begun(account_plan(), at=NOW - 300)


def _factory(
    data: dict[str, Any],
    *,
    store: Callable[[StateStore], StateStore] | None = None,
    now: Callable[[], int] | None = None,
    who: WhoRuns | None = None,
) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        services = dataclasses.replace(build_testing(now=NOW), get_config=get_config)
        if now is not None:
            services = dataclasses.replace(services, now=now)
        if who is not None:
            services = dataclasses.replace(services, who_runs=who)
        if store is None:
            return services
        opened = services.open_state_store
        wrap = store

        def open_state_store(settings: WatchdogSettings, *, create: bool) -> StateStore:
            return wrap(opened(settings, create=create))

        return dataclasses.replace(services, open_state_store=open_state_store)

    return build


def _run(cli_runner: CliRunner, data: dict[str, Any], *, as_json: bool = False, **kwargs: Any) -> Result:
    args = ["repair-reset", "--json"] if as_json else ["repair-reset"]
    return cli_runner.invoke(cli_mod.cli, args, obj=_factory(data, **kwargs))


def _envelope(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


# --- the application ------------------------------------------------------------------------------


def _config(data: dict[str, Any], timers: RecordingTimers) -> ResetConfig:
    return ResetConfig(
        budget=pass_budget(_settings(data)),
        lock_wait_s=5,
        ending_chars=4,
        deadline=ProcessDeadline(timers=timers, exit_process=refuse_exit),
    )


def test_no_deadline_outlives_a_reset_and_it_runs_only_while_the_lock_is_held(tmp_path: Path) -> None:
    data = _data(tmp_path)
    _saved(data, replace(AccountRepairs.empty(), latch=LATCH))
    events: list[str] = []
    timers = RecordingTimers(events)
    with HeldElsewhere(_store(data), free_on=2, events=events) as store:
        request = ResetRequest(by="owner", clock=FixedClock(NOW).now, stopping=lambda: False)
        outcome = run_repair_reset(store, config=_config(data, timers), request=request)
    assert events == ["lock held", "timer start 300", "lock released", "timer cancel"]
    assert timers.running == 0
    assert outcome.cleared == LATCH


def test_a_repair_found_in_progress_leaves_its_interrupted_latch_for_a_second_reset(tmp_path: Path) -> None:
    # The repair may have written and was never judged: as when a pass finds it, a person looks
    # first. The reset that found it clears no latch; the next one, run after reading the report,
    # clears the one the first left.
    data = _data(tmp_path)
    _saved(data, _running())
    first = run_repair_reset(
        _store(data), config=_config(data, RecordingTimers()), request=ResetRequest(by="o", clock=FixedClock(NOW).now)
    )
    assert first.cleared is None
    assert first.latched is not None
    assert first.latched.reason is LatchReason.INTERRUPTED
    assert first.interrupted == (OpenRepair(ACCOUNT, NOW - 300, (TARGET.device_id, PEER.device_id)),)
    assert _repairs(data).latch == first.latched
    second = run_repair_reset(
        _store(data), config=_config(data, RecordingTimers()), request=ResetRequest(by="o", clock=FixedClock(NOW).now)
    )
    assert (second.cleared, second.latched, second.interrupted) == (first.latched, None, ())
    assert _repairs(data).latch is None


def test_an_older_latch_is_cleared_and_a_repair_found_in_progress_latches_again(tmp_path: Path) -> None:
    # Both at once: the latch that stood when the reset began is cleared, and the one the run
    # leaves names the newer, unjudged cause.
    data = _data(tmp_path)
    _saved(data, replace(_running(), latch=LATCH))
    outcome = run_repair_reset(
        _store(data), config=_config(data, RecordingTimers()), request=ResetRequest(by="o", clock=FixedClock(NOW).now)
    )
    assert outcome.cleared == LATCH
    assert outcome.latched is not None
    assert outcome.latched.reason is LatchReason.INTERRUPTED
    assert _repairs(data).latch == outcome.latched


def test_the_reset_reads_its_clock_under_the_lock_after_the_wait(tmp_path: Path) -> None:
    # Every attempt at the lock another process holds takes a minute: the reset, its log line and
    # the latch the repair it finds in progress sets carry the time it loaded the state, never the
    # time it started waiting, which may be earlier than the repair it names.
    data = _data(tmp_path)
    _saved(data, replace(_running(), latch=LATCH))
    clock = FakeClock(NOW)
    with HeldElsewhere(_store(data), free_on=3, on_attempt=lambda _attempt: clock.advance(60)) as store:
        request = ResetRequest(by="owner", clock=clock.now, stopping=lambda: False)
        outcome = run_repair_reset(store, config=_config(data, RecordingTimers()), request=request)
    loaded = clock.now()
    assert loaded == NOW + 3 * 60, "control: the wait moved the clock"
    assert outcome.at == loaded
    assert outcome.latched is not None
    assert outcome.latched.since == loaded
    assert _repairs(data).latch == outcome.latched


def test_no_deadline_outlives_a_reset_the_state_file_refused(tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data, AccountRepairs.empty())
    path.write_bytes(b"not json")
    events: list[str] = []
    timers = RecordingTimers(events)
    with pytest.raises(StateFileCorruptError):
        run_repair_reset(
            _store(data), config=_config(data, timers), request=ResetRequest(by="owner", clock=FixedClock(NOW).now)
        )
    assert events == ["timer start 300", "timer cancel"]
    assert path.read_bytes() == b"not json"


# --- the command ----------------------------------------------------------------------------------


def test_repair_reset_keeps_every_repair_record(cli_runner: CliRunner, tmp_path: Path) -> None:
    # An interrupted repair and one still waiting for a speaker both stand after the reset: the
    # first still holds its account in its window, the second is still judged by the next pass.
    data = _data(tmp_path)
    interrupted = _running().interrupted(now=NOW - 240, ending_chars=4)
    records = {**interrupted.records, OTHER_ACCOUNT: _pending()}
    _saved(data, AccountRepairs(records=records, views={}, latch=LATCH))
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    after = _repairs(data)
    assert after.latch is None
    assert after.records == records
    finding = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3")
    policy = AccountRepairPolicy(enabled=True, dry_run=False, window_s=WINDOW_S, plan=None, ending_chars=4)
    refusal = after.window_problem(finding, ACCOUNT, now=NOW, policy=policy)
    assert refusal is not None
    assert refusal.reason is RefusalReason.IN_WINDOW


def test_repair_reset_turns_a_repair_in_progress_interrupted_names_it_and_leaves_its_latch(
    cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without sudo the command names the user it runs as. The latch the interruption sets stays:
    # exit 1, and the output says to read the report and reset again.
    monkeypatch.delenv("SUDO_USER", raising=False)
    data = _data(tmp_path)
    _saved(data, _running())
    result = _run(cli_runner, data)
    assert result.exit_code == 1, result.output
    path = state_file(_settings(data).state)
    assert result.stdout.splitlines() == [
        f"state file: {path}",
        "interrupted: the repair of account ...0001 started at 2026-09-27 16:20 CEST; it keeps its record and its "
        "window",
        "latch: account repair was not latched off; nothing to reset",
        "latched again: account repair is latched off since 2026-09-27 16:25 CEST: the repair of "
        "account(s) ...0001 was interrupted. It may have written and was never judged: read its report (the next "
        "pass sends it), then run `soundtouch-watchdog repair-reset` again.",
        f"reset by {getpass.getuser()} at 2026-09-27 16:25 CEST (named by SUDO_USER, else the login, else the user "
        "id: not proof of identity)",
    ]
    after = _repairs(data)
    assert after.latch is not None
    assert after.latch.reason is LatchReason.INTERRUPTED
    assert after.records[ACCOUNT].result is RepairResult.INTERRUPTED
    assert after.records[ACCOUNT].at == NOW - 300
    assert _run(cli_runner, data).exit_code == 0
    assert _repairs(data).latch is None


def test_two_accounts_ending_alike_are_named_by_one_ending_that_tells_them_apart(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # 1000001 and 2000001 end alike at the configured four characters: the latch's detail, the text
    # and the JSON all show the ending that tells them apart.
    data = _data(tmp_path)
    running = _running()
    records = {ACCOUNT: running.records[ACCOUNT], OTHER_ACCOUNT: running.records[ACCOUNT]}
    _saved(data, AccountRepairs(records=records, views={}))
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 1, result.output
    assert _envelope(result)["ok"] is False
    found = _envelope(result)["data"]
    # Named as self-check names a repair in progress: its account, its start and its speakers.
    speakers = [TARGET.device_id, PEER.device_id]
    assert found["interrupted"] == [
        {"account": "...1000001", "at": NOW - 300, "speakers": speakers},
        {"account": "...2000001", "at": NOW - 300, "speakers": speakers},
    ]
    assert found["latched"] == {
        "since": NOW,
        "reason": "interrupted",
        "detail": "the repair of account(s) ...1000001, ...2000001 was interrupted",
        "hint": None,
    }
    _saved(data, AccountRepairs(records=records, views={}))
    lines = _run(cli_runner, data).stdout.splitlines()
    assert lines[1].startswith("interrupted: the repair of account ...1000001 started")
    assert lines[2].startswith("interrupted: the repair of account ...2000001 started")


def test_nothing_latched_saves_nothing_and_exits_0(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data, AccountRepairs(records={OTHER_ACCOUNT: _pending()}, views={}))
    before = path.read_bytes()
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 0, result.output
    envelope = _envelope(result)
    assert (envelope["ok"], envelope["command"], envelope["skipped"]) == (True, "repair-reset", [])
    assert envelope["data"]["cleared"] is None
    assert envelope["data"]["saved"] is False
    assert path.read_bytes() == before


def _stuck(result: WedgeResult) -> WedgeRecord:
    # A press a later pass judged still wedged, or gave up on: it holds its speaker.
    after = AfterPress.STILL_WEDGED if result is WedgeResult.DID_NOT_HOLD else AfterPress.UNREAD
    return WedgeRecord(at=NOW - 900, name="Kitchen", account=ACCOUNT, result=result, after=after, reported=True)


@pytest.mark.parametrize(
    "result", [WedgeResult.DID_NOT_HOLD, WedgeResult.NOT_VERIFIED], ids=["did-not-hold", "not-verified"]
)
@pytest.mark.parametrize("latched", [False, True], ids=["unlatched", "latched"])
def test_repair_reset_leaves_a_held_speaker_held(
    cli_runner: CliRunner, tmp_path: Path, result: WedgeResult, latched: bool
) -> None:
    # Releasing a hold is release-speaker's act, naming the speaker; a reset never does it on the side.
    data = _data(tmp_path)
    held = AccountRepairs.empty().wedge_recorded(TARGET.device_id, _stuck(result))
    held = replace(held, latch=LATCH if latched else None)
    _saved(data, held)
    text = _run(cli_runner, data)
    assert text.exit_code == 0, text.output
    assert not [line for line in text.stdout.splitlines() if line.startswith("released")]
    assert _repairs(data).held_speakers() == held.held_speakers()
    _saved(data, held)
    envelope = _envelope(_run(cli_runner, data, as_json=True))
    assert "released" not in envelope["data"]
    assert envelope["data"]["saved"] is latched
    assert _repairs(data).held_speakers() == held.held_speakers()


@pytest.mark.parametrize("account", [ACCOUNT, None], ids=["with-account", "no-account"])
def test_repair_reset_names_an_interrupted_press_as_a_press_never_as_an_account_repair(
    cli_runner: CliRunner, tmp_path: Path, account: str | None
) -> None:
    data = _data(tmp_path)
    pressing = WedgeRecord(at=NOW - 300, name="Kitchen", account=account, result=WedgeResult.IN_PROGRESS)
    _saved(data, AccountRepairs.empty().wedge_recorded(TARGET.device_id, pressing))
    text = _run(cli_runner, data)
    assert text.exit_code == 1, text.output
    lines = text.stdout.splitlines()
    assert lines[1] == (
        f"interrupted: the POWER press on Kitchen ({TARGET.device_id}) started at 2026-09-27 16:20 CEST; it keeps "
        "its record and its window"
    )
    assert not [line for line in lines if "the repair of account" in line]
    assert _repairs(data).wedges[TARGET.device_id].result is WedgeResult.INTERRUPTED
    _saved(data, AccountRepairs.empty().wedge_recorded(TARGET.device_id, pressing))
    found = _envelope(_run(cli_runner, data, as_json=True))["data"]
    assert found["interrupted"] == []
    assert found["interrupted_presses"] == [{"device_id": TARGET.device_id, "name": "Kitchen", "at": NOW - 300}]
    assert found["latched"]["detail"] == "the POWER press on Kitchen was interrupted"


def test_the_envelope_names_who_reset_when_and_what(
    cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # sudo puts the person in SUDO_USER: the account the command runs as is serve's. Anyone can
    # set it, so it is only a name: its control characters never reach the log line or the output.
    monkeypatch.setenv("SUDO_USER", "ali\x1b[2Jce\n")
    data = _data(tmp_path)
    path = _saved(data, replace(AccountRepairs.empty(), latch=LATCH))
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"] == {
        "state_file": str(path),
        # A spread latch carries the sentence self-check and the report print beside it.
        "cleared": {"since": NOW - 600, "reason": "spread", "detail": LATCH.detail, "hint": SPREAD_BY_HAND},
        "interrupted": [],
        "latched": None,
        "reset_by": "ali[2Jce",
        "reset_at": NOW,
        "saved": True,
    }
    assert (
        "reset by ali[2Jce at 2026-09-27 16:25 CEST (named by SUDO_USER, else the login, else the user id: not proof "
        "of identity)"
    ) in _run(cli_runner, data).stdout.splitlines()


def test_a_user_with_no_name_still_resets_and_is_named_by_the_user_id(
    cli_runner: CliRunner, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A container run as a bare UID:GID has no passwd entry and no USER or LOGNAME, so the login
    # name cannot be had; the name is only logged and printed, so the reset clears the latch anyway.
    error = OSError("No username set in the environment")
    who = partial(who_runs, environ={}, login=NamelessLogin(error), uid=lambda: 10001)
    data = _data(tmp_path)
    _saved(data, replace(AccountRepairs.empty(), latch=LATCH))
    with caplog.at_level(logging.INFO):
        result = cli_runner.invoke(cli_mod.cli, ["repair-reset"], obj=_factory(data, who=who))
    assert result.exit_code == 0, result.output
    assert _repairs(data).latch is None
    assert (
        "reset by uid 10001 at 2026-09-27 16:25 CEST (named by SUDO_USER, else the login, else the user id: not "
        "proof of identity)"
    ) in result.stdout.splitlines()
    assert "repair-reset by uid 10001: latch cleared" in [record.getMessage() for record in caplog.records]


def test_repair_reset_waits_for_the_state_lock(cli_runner: CliRunner, tmp_path: Path) -> None:
    # A helper holds the lock and, holding it, saves a write-ahead record over a latched state.
    # The reset writes nothing and does not end while the lock is held; afterwards the file holds
    # that record, turned interrupted, and its latch, the older one cleared: the reset read the
    # state the helper left.
    data = _data(tmp_path)
    path = _saved(data, replace(AccountRepairs.empty(), latch=LATCH))
    holder = _store(data)
    saved, release = threading.Event(), threading.Event()

    def hold() -> None:
        with holder.lock():
            holder.save(replace(holder.load(), account_repairs=replace(_running(), latch=LATCH)))
            saved.set()
            release.wait(JOIN_S)

    helper = threading.Thread(target=hold)
    helper.start()
    assert saved.wait(JOIN_S)
    written = path.read_bytes()
    results: list[Result] = []
    worker = threading.Thread(target=lambda: results.append(_run(cli_runner, data)))
    try:
        worker.start()
        worker.join(timeout=WAITING_S)
        waited = worker.is_alive()
        untouched = path.read_bytes() == written
    finally:
        # A reset that waits is let go here, so the test fails instead of hanging.
        release.set()
        helper.join(JOIN_S)
        worker.join(JOIN_S)
    assert waited, "repair-reset did not wait for the state lock"
    assert untouched, "repair-reset wrote while another process held the state lock"
    (result,) = results
    assert result.exit_code == 1, result.output
    lock = path.with_name("state.json.lock")
    assert (
        f"waiting for the state lock {lock}: another process holds it (a serve pass or another watchdog command)"
        in result.stderr.splitlines()
    )
    after = _repairs(data)
    assert after.latch is not None
    assert after.latch.reason is LatchReason.INTERRUPTED
    assert after.records[ACCOUNT].result is RepairResult.INTERRUPTED


def test_the_command_stamps_the_reset_with_the_time_it_got_the_lock(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The clock moves on ten minutes while the reset waits for the lock; the time it prints and
    # the latch the repair it finds in progress sets are those of the load, after the wait.
    data = _data(tmp_path)
    _saved(data, _running())
    clock = FakeClock(NOW)
    holder = _store(data)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with holder.lock():
            held.set()
            release.wait(JOIN_S)

    helper = threading.Thread(target=hold)
    helper.start()
    assert held.wait(JOIN_S)
    results: list[Result] = []
    worker = threading.Thread(target=lambda: results.append(_run(cli_runner, data, as_json=True, now=clock.now)))
    try:
        worker.start()
        worker.join(timeout=WAITING_S)
        waited = worker.is_alive()
        clock.advance(600)
    finally:
        release.set()
        helper.join(JOIN_S)
        worker.join(JOIN_S)
    assert waited, "control: repair-reset did not wait for the state lock"
    (result,) = results
    found = _envelope(result)["data"]
    assert found["reset_at"] == NOW + 600
    assert found["latched"]["since"] == NOW + 600


def test_a_lock_held_past_the_bound_exits_2_changing_nothing(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data, replace(AccountRepairs.empty(), latch=LATCH))
    before = path.read_bytes()
    held: list[HeldElsewhere] = []

    def held_elsewhere(store: StateStore) -> StateStore:
        held.append(HeldElsewhere(store))
        return held[-1]

    try:
        result = _run(cli_runner, data, as_json=True, store=held_elsewhere)
    finally:
        for store in held:
            store.__exit__(None, None, None)
    assert result.exit_code == 2, result.output
    lock = path.with_name("state.json.lock")
    message = f"the state lock {lock} stayed held for 330 s; nothing was changed"
    assert f"Error: {message}" in result.stderr.splitlines()
    assert _envelope(result)["error"]["kind"] == "lock"
    assert path.read_bytes() == before


def test_without_a_state_file_it_exits_78_naming_the_path(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 78, result.output
    assert str(state_file(_settings(data).state)) in result.stderr
    assert _envelope(result)["error"]["kind"] == "config"


@pytest.mark.parametrize(
    ("exc", "kind", "word"),
    [
        (StateFileMissingError(Path("state.json")), ErrorKind.CONFIG, "config"),
        (StateFileCorruptError(Path("state.json")), ErrorKind.STATE, "state"),
        (StateLockBusyError(Path("state.json.lock"), timeout_s=5), ErrorKind.LOCK, "lock"),
        (StateLockWaitStoppedError(Path("state.json.lock")), ErrorKind.LOCK, "lock"),
        (RuntimeError("boom"), ErrorKind.INTERNAL, "internal"),
    ],
    ids=["missing", "corrupt", "busy", "stopped", "crash"],
)
def test_a_state_refusal_names_its_kind_as_a_member_and_the_envelope_as_its_value(
    exc: Exception, kind: ErrorKind, word: str
) -> None:
    # The kind decides crash or refusal by member, so a misspelt kind cannot take the refusal path;
    # the envelope's error.kind stays the plain word it always was.
    refusal = state_error_refusal(exc, unchanged="nothing was changed")
    assert refusal.kind is kind
    assert refusal.kind.value == word


_PROBE_LOG = logging.getLogger("tests.state-command-probe")


def _probe_command(*, show_traceback: bool) -> StateCommand:
    """A command whose every field differs from the defaults the commands use."""
    return StateCommand(
        name="probe-command", unchanged="nothing probed", as_json=True, show_traceback=show_traceback, log=_PROBE_LOG
    )


def test_a_lock_refusal_carries_the_command_s_name_unchanged_words_envelope_and_logger(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    busy = StateLockBusyError(Path("state.json.lock"), timeout_s=5)

    with caplog.at_level(logging.ERROR, logger=_PROBE_LOG.name), pytest.raises(click_exceptions.Exit) as exited:
        refuse_state(click.Context(click.Command("probe-command")), busy, command=_probe_command(show_traceback=False))

    out, err = capsys.readouterr()
    assert exited.value.exit_code == 2
    assert "Error: the state lock state.json.lock stayed held for 5 s; nothing probed" in err.splitlines()
    assert out.startswith("{"), "no envelope on stdout"
    assert json.loads(out)["command"] == "probe-command"
    assert [(record.name, record.getMessage()) for record in caplog.records] == [
        (_PROBE_LOG.name, "probe-command refused")
    ]


@pytest.mark.parametrize("show_traceback", [False, True], ids=["no-traceback", "traceback"])
def test_a_crash_shows_its_traceback_only_when_the_command_says_so(
    capsys: pytest.CaptureFixture[str], show_traceback: bool
) -> None:
    try:
        raise RuntimeError("boom")
    except RuntimeError as exc:
        crash = exc

    with pytest.raises(click_exceptions.Exit):
        refuse_state(
            click.Context(click.Command("probe-command")), crash, command=_probe_command(show_traceback=show_traceback)
        )

    assert ("Traceback (most recent call last)" in capsys.readouterr().err) is show_traceback


@pytest.mark.parametrize("flags", [[], ["--traceback"]], ids=["no-traceback", "traceback"])
def test_a_crash_of_repair_reset_shows_its_traceback_only_when_asked(
    cli_runner: CliRunner, tmp_path: Path, flags: list[str]
) -> None:
    # repair and release-speaker refuse through the same run_or_refuse_state.
    data = _data(tmp_path)
    _saved(data, AccountRepairs.empty())

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("boom")

    def services() -> AppServices:
        return replace(_factory(data)(), run_repair_reset=boom)

    result = cli_runner.invoke(cli_mod.cli, [*flags, "repair-reset"], obj=services)
    assert result.exit_code == 2
    assert ("Traceback (most recent call last)" in result.stderr) is bool(flags)


def test_a_corrupt_state_file_exits_2_and_is_left_for_serve(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = _saved(data, AccountRepairs.empty())
    path.write_bytes(b"not json")
    result = _run(cli_runner, data, as_json=True)
    assert result.exit_code == 2, result.output
    assert _envelope(result)["error"]["kind"] == "state"
    assert path.read_bytes() == b"not json"


#: kinds listed: how repair-reset names what the latch stops
RESET_WORDS: dict[tuple[str, ...], str] = {
    ("account-short",): "account repair",
    ("account-short", "wedged"): "preset and POWER-press repair",
    ("wedged",): "POWER-press repair",
}


@pytest.mark.parametrize("kinds", list(RESET_WORDS), ids=["+".join(kinds) for kinds in RESET_WORDS])
def test_repair_reset_names_only_the_configured_repairs(
    cli_runner: CliRunner, tmp_path: Path, kinds: tuple[str, ...]
) -> None:
    # A site without wedged keeps 0.2.0's "account repair".
    data = _data(tmp_path)
    data["watchdog"]["repair"] = {"kinds": list(kinds)}
    _saved(data, AccountRepairs.empty())
    result = _run(cli_runner, data)
    assert result.exit_code == 0, result.output
    assert f"latch: {RESET_WORDS[kinds]} was not latched off; nothing to reset" in result.stdout.splitlines()
