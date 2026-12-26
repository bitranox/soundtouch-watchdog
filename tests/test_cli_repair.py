"""``repair``: one account repair the owner asks for, bound by the lock, window, latch and deadline a pass keeps.

The application runs on the in-process site, the real file state store and the production writer
sending to the fake service, with a clock the quiet wait moves on and a recording deadline. The
account's copy lacks button 3 while both speakers hold it: a pass over the whole account takes the
last-known-goods, and a pass one confirm hold before the command arms the fault, so the command,
after its quiet period, finds it confirmed. A lock "another process" holds is the real store's lock
taken in a helper thread. The command runs end to end through the testing composition, whose
``repair`` moves its own clock on at each wait.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import threading
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.cli.commands.repair import (
    REPAIR_EXIT_CODES,
    REPAIR_OFF,
    repair_envelope,
    repair_not_live,
)
from soundtouch_watchdog.adapters.config.watchdog import (
    WatchdogSettings,
    load_watchdog_settings,
    pass_budget,
    pass_config,
    state_file,
    state_lock_wait_s,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    OTHER_ACCOUNT,
    PEER,
    SERVICE,
    SIX,
    TARGET,
    THIN_AT_3,
    account_plan,
    account_site,
    orion_rows,
    presets_body,
    stored_body,
    with_slot_times,
)
from soundtouch_watchdog.adapters.memory.serve import RecordingTimers, SimulatedKill, refuse_exit
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, FixedClock, ManualMonotonic, RequestClock
from soundtouch_watchdog.adapters.memory.state import HeldElsewhere
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.adapters.state.settings_file import SettingsFile
from soundtouch_watchdog.application.account_repair import AccountRepairPorts
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.repair_command import (
    RepairCommandConfig,
    RepairCommandOutcome,
    RepairCommandRequest,
    RepairEnd,
    SpeakerFound,
    SpeakerQuery,
    run_repair_command,
)
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, run_pass
from soundtouch_watchdog.composition import AppServices, build_testing, preset_storer_for, repair_runner, writer_for
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, AccountRepairs, LatchReason, RepairLatch
from soundtouch_watchdog.domain.ahead_note import NotedTime
from soundtouch_watchdog.domain.digest import shown_not_before
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.policy import record_delivery
from soundtouch_watchdog.domain.readings import DeviceRef
from soundtouch_watchdog.domain.repair_types import RefusalReason, RepairResult
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner, Result

    from soundtouch_watchdog.application.ports import RepairWriter, StateStore
    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.repair_types import AdoptAttempt, RepairWrite

NOW = 1_790_519_400
HOLD_S = 300
STEP_S = 600
QUIET_S = 180
WHOLE = stored_body(orion_rows())
#: How long a test waits for a command it ran in a thread; never the behaviour under test.
JOIN_S = 20.0
#: How long a command that waits for the lock is given to show it waits.
WAITING_S = 1.0


def _data(tmp_path: Path, *, enabled: bool = True, live: bool = True) -> dict[str, Any]:
    # A live account repair is sized for all six buttons: 245 s, and the 441 s deadline that needs.
    return {
        "watchdog": {
            "service_url": SERVICE,
            "intervals": {"site_pass_s": STEP_S, "pass_deadline_s": 441},
            "alerts": {"site": "home", "confirm_hold_s": HOLD_S, "timezone": "Europe/Vienna"},
            "ntfy": {"topic": "watchdog-home"},
            "state": {"directory": str(tmp_path / "state")},
            "repair": {
                "enabled": enabled,
                "dry_run": False,
                "kinds": ["account-short"],
                "speaker_service_url": SERVICE,
                "repair_budget_s": 245,
                "account": {"dry_run": not live},
            },
        }
    }


def _no_settle() -> list[float]:
    return []


@dataclass
class Rig:
    """The account site, its settings, the command's clock and deadline, and every settle waited."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock | RequestClock = field(default_factory=lambda: FakeClock(NOW))
    timers: RecordingTimers = field(default_factory=RecordingTimers)
    exits: list[int] = field(default_factory=list[int])
    settles: list[float] = field(default_factory=_no_settle)

    def store(self, *, create: bool = False) -> FileStateStore:
        return FileStateStore(state_file(self.settings.state), clock=FixedClock(NOW), create=create)

    def run_pass(self, *, at: int, settings: WatchdogSettings | None = None) -> PassOutcome:
        passes = settings or self.settings
        opener = site_opener(transport=self.site.transport(), clock=FixedClock(at))
        with opener(passes) as access:
            return run_pass(
                access, self.store(create=True), kind=PassKind.SITE, config=pass_config(passes, notifiers=())
            )

    def delivered(self, outcome: PassOutcome, *, at: int) -> None:
        """Book every alert and recovery ``outcome`` made due as delivered at ``at``, as the serve loop does."""
        folded = outcome.folded

        def booked(state: StoredState) -> StoredState:
            keys = record_delivery(state.watch.keys, folded, alerts=folded.alerts, recoveries=folded.recoveries, now=at)
            return replace(state, watch=replace(state.watch, keys=keys))

        self.change(booked)

    def config(self, *, wait: Callable[[float], None] | None = None) -> RepairCommandConfig:
        deadline = ProcessDeadline(
            timers=self.timers, exit_process=self.exits.append, monotonic=ManualMonotonic(), dump=lambda: None
        )
        return RepairCommandConfig(
            passes=pass_config(self.settings, notifiers=()),
            budget=pass_budget(self.settings),
            lock_wait_s=JOIN_S,
            deadline=deadline,
            wait=wait or self.clock.advance,
        )

    def command(
        self,
        *,
        dry_run: bool = False,
        speaker: str = TARGET.device_id,
        wait: Callable[[float], None] | None = None,
        writer: RepairWriter | None = None,
        settle: Callable[[float], None] | None = None,
        stopping: Callable[[], bool] | None = None,
    ) -> RepairCommandOutcome:
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        chosen = writer if writer is not None else writer_for(self.settings, transport=self.site.transport())
        storer = preset_storer_for(self.settings, transport=self.site.transport())
        ports = None
        if not dry_run:
            # A dry run gets no writer, as the composition gives it none; a dry config makes none.
            assert chosen is not None or storer is not None
            settled = settle or self.settles.append
            ports = AccountRepairPorts(writer=chosen, storer=storer, wait=settled, monotonic=ManualMonotonic())
        request = RepairCommandRequest(speaker=SpeakerQuery.parse(speaker), dry_run=dry_run, stopping=stopping)
        with opener(self.settings) as access:
            return run_repair_command(access, self.store(), config=self.config(wait=wait), request=request, ports=ports)

    def record(self) -> AccountRepairRecord | None:
        store = self.store()
        with store.lock():
            return store.load().account_repairs.records.get(ACCOUNT)

    def bytes(self) -> bytes:
        return state_file(self.settings.state).read_bytes()

    def judged_after_s(self) -> int:
        """How old a repair must be before a regular pass judges it."""
        return pass_config(self.settings, notifiers=()).account_repair.min_age_s

    def change(self, change: Callable[[StoredState], StoredState]) -> None:
        store = self.store()
        with store.lock():
            store.save(change(store.load()))


def _armed(tmp_path: Path, data: dict[str, Any] | None = None) -> Rig:
    # A pass over the whole account takes every last-known-good; then the copy loses button 3 and
    # a pass one confirm hold before the command arms the fault.
    rig = Rig(site=account_site(), settings=load_watchdog_settings(data or _data(tmp_path)))
    thin = dict(rig.site.stored)
    rig.site.stored.update(dict.fromkeys(thin, WHOLE))
    rig.run_pass(at=NOW - STEP_S)
    rig.site.stored.update(thin)
    rig.run_pass(at=NOW - HOLD_S)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    return rig


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return _armed(tmp_path)


def _reasons(outcome: RepairCommandOutcome) -> list[RefusalReason]:
    return [refusal.reason for refusal in outcome.refused]


def _pending() -> AccountRepairRecord:
    # A repair of the account a pass made while the command waited, its peer still to be judged.
    return AccountRepairRecord(
        at=NOW,
        result=RepairResult.NOT_VERIFIED,
        target=TARGET.device_id,
        writes=(),
        before={TARGET.device_id: SIX, PEER.device_id: SIX},
        after={TARGET.device_id: SIX},
        pending_verify=(PEER.device_id,),
        detail="adopted button 3",
    )


# --- the repair -----------------------------------------------------------------------------------


def test_the_command_waits_the_quiet_period_then_repairs_and_leaves_the_record(rig: Rig) -> None:
    outcome = rig.command(speaker=TARGET.ip)
    assert outcome.waited_s == QUIET_S
    assert rig.site.adopted == [(TARGET.ip, 3)]
    assert outcome.attempt is not None
    assert outcome.attempt.outcome.result is RepairResult.NOT_VERIFIED
    assert outcome.judged_from == NOW + QUIET_S + rig.judged_after_s()
    assert outcome.saved
    record = rig.record()
    assert record is not None
    assert record.result is outcome.attempt.outcome.result
    assert record.at == NOW + QUIET_S


def test_the_command_waits_until_the_faulty_button_has_stood_its_confirm_hold(rig: Rig) -> None:
    # Run 50 s after the arming pass, the hold (300 s) ends later than the quiet period (180 s).
    rig.clock = FakeClock(NOW - HOLD_S + 50)
    outcome = rig.command()
    assert outcome.waited_s == HOLD_S - 50
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_the_quiet_wait_is_counted_from_the_clock_read_after_the_first_read(rig: Rig) -> None:
    # Every request moves the clock a second: what the first read took is not waited again.
    clock = RequestClock(rig.site, NOW - len(rig.site.requests))
    rig.clock = clock
    before = len(rig.site.requests)
    read: list[int] = []

    def wait(seconds: float) -> None:
        if not read:
            read.append(len(rig.site.requests) - before)
        clock.advance(seconds)

    outcome = rig.command(wait=wait)
    (took,) = read
    assert took > 0
    assert outcome.waited_s == QUIET_S - took
    assert rig.site.adopted == [(TARGET.ip, 3)]


def _fault_no_pass_saw(tmp_path: Path) -> Rig:
    # Both passes saw the account whole; the copy loses button 3 only after them.
    rig = _healthy(tmp_path)
    rig.site.stored.update(account_site().stored)
    return rig


def test_a_fault_no_pass_has_seen_is_refused_at_once_without_waiting(tmp_path: Path) -> None:
    # Nothing but a pass can confirm a fault no pass has seen, so waiting cannot help.
    rig = _fault_no_pass_saw(tmp_path)
    waits: list[float] = []
    outcome = rig.command(wait=waits.append)
    assert (outcome.waited_s, waits) == (0.0, [])
    assert rig.clock.now() == NOW
    assert set(_reasons(outcome)) == {RefusalReason.NOT_CONFIRMED}
    assert rig.site.adopted == []


def test_the_command_says_a_pass_confirms_a_fault_no_pass_has_seen_and_exits_1(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    rig = _fault_no_pass_saw(tmp_path)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert result.exit_code == 1, result.output
    lines = result.stdout.splitlines()
    assert "waited 0 s before the state lock" in lines
    said = "the fault is not confirmed yet; a serve pass confirms it, and repair can be run after that"
    assert f"refused (not-confirmed) for {TARGET.name} ({TARGET.device_id}): {said}" in lines
    as_json = _envelope(_cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json"))["data"]
    assert (as_json["waited_s"], as_json["result"]) == (0.0, None)
    assert {(item["reason"], item["detail"]) for item in as_json["refused"]} == {("not-confirmed", said)}
    assert rig.site.adopted == []


def _armed_until(at: int, kind: FindingKind = FindingKind.ACCOUNT_SHORT) -> Callable[[StoredState], StoredState]:
    # Both speakers' keys with their confirm hold armed until ``at``, built directly: the command
    # repairs the account, so a fault of either speaker it can confirm is one it may repair.
    held = {AlertKey(kind, device.device_id) for device in (TARGET, PEER)}

    def change(state: StoredState) -> StoredState:
        keys = {
            key: replace(key_state, confirm_at=at) if key in held else key_state
            for key, key_state in state.watch.keys.items()
        }
        return replace(state, watch=replace(state.watch, keys=keys))

    return change


def _dated(at: int, *passes: int) -> Callable[[StoredState], StoredState]:
    """The account's view with every time at ``at``, as passes at ``passes`` noted it."""

    def change(state: StoredState) -> StoredState:
        view = state.account_repairs.views[ACCOUNT]
        view = with_slot_times(
            replace(view, since=NotedTime(at)), {device.device_id: {3: at} for device in (TARGET, PEER)}
        )
        for now in passes:
            view = view.noted(now=now)
        return replace(state, account_repairs=replace(state.account_repairs, views={ACCOUNT: view}))

    return change


def test_a_confirm_hold_that_ends_after_the_quiet_period_is_waited_out(rig: Rig) -> None:
    rig.change(_armed_until(NOW + 250))
    outcome = rig.command()
    assert outcome.waited_s == 250
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_a_confirm_hold_armed_by_a_clock_far_ahead_is_not_waited_for(rig: Rig) -> None:
    # The next pass arms such a hold again from its own time, so only a pass can confirm it.
    rig.change(_armed_until(NOW + 10 * HOLD_S))
    outcome = rig.command()
    assert outcome.waited_s == 0
    assert set(_reasons(outcome)) == {RefusalReason.NOT_CONFIRMED}
    assert rig.site.adopted == []


def test_a_fault_dated_ahead_of_the_clock_waits_from_the_pass_that_saw_it_so(rig: Rig) -> None:
    # The host's clock was two hours ahead when the button went, and a pass 100 s ago, the first at
    # the right time, noted it: the confirm hold ends one hold after that pass.
    rig.change(_armed_until(NOW - 1))
    rig.change(_dated(NOW + 7200, NOW - 100))
    outcome = rig.command()
    assert outcome.waited_s == HOLD_S - 100
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_a_clock_that_reaches_the_fault_s_time_during_the_wait_starts_no_second_hold(rig: Rig) -> None:
    # Two passes saw the button's time ahead, 390 s apart, so its hold is over; the clock reaches
    # that time while the command waits its quiet period.
    rig.change(_armed_until(NOW - 1))
    rig.change(_dated(NOW + 50, NOW - 400, NOW - 10))
    outcome = rig.command()
    assert outcome.waited_s == QUIET_S
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_a_button_lost_again_during_the_wait_is_not_aged_by_the_first_read_s_note(rig: Rig) -> None:
    # The first read saw the button's time ahead, long waited for; while the command waits, a pass
    # sees the button healthy and lost again, so its time is that pass's own.
    rig.change(_armed_until(NOW - 1))
    rig.change(_dated(NOW + 50, NOW - 400, NOW - 10))

    def wait(seconds: float) -> None:
        rig.change(_dated(NOW + 100))
        rig.clock.advance(seconds)

    outcome = rig.command(wait=wait)
    assert rig.site.adopted == []
    assert set(_reasons(outcome)) == {RefusalReason.SLOT_NOT_CONFIRMED}


def test_the_quiet_wait_from_the_first_read_is_not_aged_by_an_older_note(rig: Rig) -> None:
    # The account's times lie ahead and have been waited for since two hours ago. The quiet period
    # starts at the command's own first read, and the clock steps back by a minute during the wait.
    rig.change(_armed_until(NOW - 100))
    rig.change(_dated(NOW + 9999, NOW - 7200))
    # The wait comes in slices: only the first one meets the step.
    steps = iter((-60,))
    outcome = rig.command(wait=lambda _seconds: rig.clock.advance(next(steps, 0)))
    assert rig.site.adopted == []
    assert set(_reasons(outcome)) == {RefusalReason.NOT_QUIET}


def test_a_fault_of_another_speaker_the_choice_can_confirm_keeps_the_quiet_wait(rig: Rig) -> None:
    # The named speaker's own key only a pass can confirm, its peer's confirmed: the command
    # repairs the account, so it waits the quiet period for the peer's fault.
    key = AlertKey(FindingKind.ACCOUNT_SHORT, TARGET.device_id)

    def far_ahead(state: StoredState) -> StoredState:
        keys = {**state.watch.keys, key: replace(state.watch.keys[key], confirm_at=NOW + 10 * HOLD_S)}
        return replace(state, watch=replace(state.watch, keys=keys))

    rig.change(far_ahead)
    outcome = rig.command(dry_run=True)
    assert outcome.waited_s == QUIET_S
    assert outcome.attempt is not None
    assert outcome.attempt.outcome.plan is not None
    assert outcome.attempt.outcome.plan.target == PEER


def _back_inside_its_cooldown(tmp_path: Path, data: dict[str, Any]) -> Rig:
    # Built by the real fold, each due alert and recovery booked as the serve loop books it: the
    # fault alerted, recovered and came back while its alert's cooldown still runs. The passes run
    # with account repair off, so none of them plans a repair the command would then wait behind.
    rig = _healthy(tmp_path, data)
    off = load_watchdog_settings(_data(tmp_path, enabled=False))
    copies = {
        NOW - 2700: THIN_AT_3,
        NOW - 2400: THIN_AT_3,
        NOW - 2100: THIN_AT_3,
        NOW - 1800: orion_rows(),
        NOW - 1500: THIN_AT_3,
        NOW - 1200: THIN_AT_3,
    }
    for at, rows in copies.items():
        rig.site.stored.update(dict.fromkeys(rig.site.stored, stored_body(rows)))
        rig.delivered(rig.run_pass(at=at, settings=off), at=at)
    return rig


def test_a_fault_back_inside_its_alert_cooldown_is_refused_at_once_without_waiting(tmp_path: Path) -> None:
    # The fold never arms a confirm hold while a key cools down, so no wait can confirm the fault:
    # only a pass after the cooldown ends arms its hold.
    rig = _back_inside_its_cooldown(tmp_path, _data(tmp_path))
    store = rig.store()
    with store.lock():
        cooling = store.load().watch.keys[AlertKey(FindingKind.ACCOUNT_SHORT, TARGET.device_id)]
    assert (cooling.confirm_at, cooling.alerted) == (None, False)
    assert cooling.last_alert_at is not None
    assert NOW - cooling.last_alert_at < rig.settings.alerts.cooldown_s
    waits: list[float] = []
    outcome = rig.command(wait=waits.append)
    assert (outcome.waited_s, waits) == (0.0, [])
    assert set(_reasons(outcome)) == {RefusalReason.IN_COOLDOWN}
    assert rig.site.adopted == []


def test_a_fault_back_inside_its_cooldown_says_a_pass_after_it_confirms_the_fault(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    rig = _back_inside_its_cooldown(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert result.exit_code == 1, result.output
    refused = [line for line in result.stdout.splitlines() if line.startswith("refused (")]
    assert [line.split(": ", 1)[0] for line in refused] == [
        f"refused (in-cooldown) for {device.name} ({device.device_id})" for device in (TARGET, PEER)
    ]
    hint = "; a serve pass after the cooldown ends confirms the fault, and repair can be run after that pass"
    assert all(line.endswith(hint) for line in refused), refused
    as_json = _envelope(_cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json"))["data"]
    assert all(item["detail"].endswith(hint) for item in as_json["refused"])
    assert rig.site.adopted == []


def test_a_change_before_the_first_read_is_waited_out_not_refused(rig: Rig) -> None:
    # The peer's button 2 changed after the last pass: the quiet period runs from the command's
    # own first read, which saw the change, so the read under the lock finds the account quiet.
    changed = replace(SIX[1], name="Other station")
    rig.site.speakers[PEER.ip].presets = presets_body(tuple(changed if p.slot == 2 else p for p in SIX))
    outcome = rig.command()
    assert outcome.saved
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_a_repair_left_in_progress_is_turned_interrupted_saved_and_latches(rig: Rig) -> None:
    # A repair a killed process left in progress: the command, a lock holder, turns it
    # interrupted, which latches account repair off, saves that and repairs nothing.
    store = rig.store()
    with store.lock():
        state = store.load()
        store.save(replace(state, account_repairs=state.account_repairs.begun(account_plan(), at=NOW - 60)))
    outcome = rig.command()
    assert set(_reasons(outcome)) == {RefusalReason.LATCHED}
    assert outcome.saved
    record = rig.record()
    assert record is not None
    assert record.result is RepairResult.INTERRUPTED
    assert rig.site.adopted == []


def test_a_dry_run_judges_the_same_writes_nothing_and_saves_nothing(rig: Rig) -> None:
    before = rig.bytes()
    outcome = rig.command(dry_run=True)
    assert outcome.attempt is not None
    assert outcome.attempt.outcome.result is RepairResult.DRY_RUN
    assert rig.site.adopted == []
    assert not outcome.saved
    assert rig.bytes() == before


def test_a_speaker_nobody_knows_is_named_and_nothing_is_locked_or_written(rig: Rig) -> None:
    before = rig.bytes()
    outcome = rig.command(speaker="192.0.2.99")
    assert outcome.found is SpeakerFound.UNKNOWN
    assert outcome.account is None
    assert rig.timers.timers == []
    assert rig.bytes() == before


def test_a_device_id_is_matched_in_any_case_and_the_speaker_found_is_named(rig: Rig) -> None:
    outcome = rig.command(speaker=TARGET.device_id.lower())
    assert outcome.found is SpeakerFound.FOUND
    assert outcome.speaker == TARGET
    assert rig.site.adopted == [(TARGET.ip, 3)]


def _peer_remembered_at_the_target_s_address(state: StoredState) -> StoredState:
    # The peer's last-known-good still has the address the target holds now.
    baselines = dict(state.watch.baselines)
    baselines[PEER.device_id] = replace(baselines[PEER.device_id], device=replace(PEER, ip=TARGET.ip))
    return replace(state, watch=replace(state.watch, baselines=baselines))


def test_an_address_two_speakers_answer_to_is_refused_naming_both(rig: Rig) -> None:
    rig.change(_peer_remembered_at_the_target_s_address)
    before = rig.bytes()
    outcome = rig.command(speaker=TARGET.ip)
    assert outcome.found is SpeakerFound.AMBIGUOUS
    assert {device.device_id for device in outcome.candidates} == {TARGET.device_id, PEER.device_id}
    assert outcome.speaker is None
    assert rig.timers.timers == []
    assert rig.bytes() == before
    assert rig.site.adopted == []


#: A speaker only remembered, whose last-known-good names no account; nothing answers at its address.
SILENT = DeviceRef(ip="192.0.2.13", device_id="F0F000000003", name="Speaker 3")


def _remembered_as(state: StoredState, device: DeviceRef, *, account: str) -> StoredState:
    baselines = dict(state.watch.baselines)
    baselines[device.device_id] = replace(baselines[TARGET.device_id], device=device, account=account)
    return replace(state, watch=replace(state.watch, baselines=baselines))


def _silent_remembered(state: StoredState) -> StoredState:
    return _remembered_as(state, SILENT, account="")


def test_a_speaker_found_with_no_account_is_told_apart_from_one_not_found(rig: Rig) -> None:
    rig.change(_silent_remembered)
    before = rig.bytes()
    outcome = rig.command(speaker=SILENT.device_id)
    assert outcome.found is SpeakerFound.NO_ACCOUNT
    assert outcome.speaker == SILENT
    assert outcome.account is None
    assert rig.timers.timers == []
    assert rig.bytes() == before


def test_the_command_repairs_only_the_named_speaker_s_account(rig: Rig) -> None:
    # The named speaker is only remembered, with another account; the faulty account of the
    # speakers that answer is a pass's to repair, not this command's.
    rig.change(lambda state: _remembered_as(state, SILENT, account=OTHER_ACCOUNT))
    outcome = rig.command(speaker=SILENT.device_id)
    assert (outcome.found, outcome.account) == (SpeakerFound.FOUND, OTHER_ACCOUNT)
    assert outcome.attempt is None
    assert rig.site.adopted == []


def _healthy(tmp_path: Path, data: dict[str, Any] | None = None) -> Rig:
    # Every copy of the account holds every button, on both passes: no account-short finding.
    rig = Rig(site=account_site(), settings=load_watchdog_settings(data or _data(tmp_path)))
    rig.site.stored.update(dict.fromkeys(rig.site.stored, WHOLE))
    rig.run_pass(at=NOW - STEP_S)
    rig.run_pass(at=NOW - HOLD_S)
    return rig


def test_an_account_this_read_finds_no_fault_in_is_nothing_to_repair_not_a_refusal(tmp_path: Path) -> None:
    rig = _healthy(tmp_path)
    for dry_run in (False, True):
        outcome = rig.command(dry_run=dry_run)
        assert (outcome.found, outcome.attempt, outcome.refused) == (SpeakerFound.FOUND, None, ())
        assert outcome.nothing_to_repair
    assert rig.site.adopted == []


def test_the_plan_shown_is_always_the_attempt_s_own(rig: Rig) -> None:
    # The plan is read from the attempt, so an outcome cannot carry one attempt with another's plan.
    outcome = rig.command(dry_run=True)
    assert outcome.attempt is not None
    assert outcome.plan is outcome.attempt.outcome.plan
    assert outcome.plan is not None
    assert replace(outcome, attempt=None).plan is None


def test_a_stop_before_the_lock_is_not_nothing_to_repair(tmp_path: Path) -> None:
    # Stopped before the lock, the command never read the account under it: it cannot tell.
    outcome = _healthy(tmp_path).command(stopping=lambda: True)
    assert (outcome.stopped, outcome.attempt, outcome.refused) == (True, None, ())
    assert not outcome.nothing_to_repair


def test_a_refused_repair_is_not_nothing_to_repair(rig: Rig) -> None:
    # The control: a latch refuses the armed fault, so there was something to repair.
    rig.change(
        lambda state: replace(
            state,
            account_repairs=replace(
                state.account_repairs, latch=RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail="spread")
            ),
        )
    )
    outcome = rig.command()
    assert outcome.attempt is None
    assert outcome.refused
    assert not outcome.nothing_to_repair


def test_a_change_the_second_read_sees_restarts_the_quiet_period(rig: Rig) -> None:
    # The peer drops button 2 while the command waits: the read under the lock sees a changed account.
    peer = rig.site.speakers[PEER.ip]
    changed = replace(SIX[1], name="Other station")

    def wait(seconds: float) -> None:
        peer.presets = presets_body(tuple(changed if preset.slot == 2 else preset for preset in SIX))
        rig.clock.advance(seconds)

    outcome = rig.command(wait=wait)
    assert rig.site.adopted == []
    assert outcome.attempt is not None
    refusal = outcome.attempt.outcome.refusal
    assert refusal is not None
    assert refusal.reason is RefusalReason.NOT_QUIET


def test_a_read_under_the_lock_that_could_not_reach_the_service_could_not_tell(rig: Rig) -> None:
    # The first read saw the fault and waited for it; the service went down before the read under
    # the lock, which then sees no copy at all: that is no healthy account, so it is not "nothing".
    def wait(seconds: float) -> None:
        rig.site.service_up = False
        rig.clock.advance(seconds)

    outcome = rig.command(wait=wait)
    assert (outcome.attempt, outcome.refused) == (None, ())
    assert outcome.end is RepairEnd.UNTOLD
    assert outcome.unseen == (TARGET, PEER)
    assert REPAIR_EXIT_CODES[outcome.end] == 2
    assert not outcome.nothing_to_repair
    assert rig.site.adopted == []


def test_a_copy_the_read_under_the_lock_could_not_read_could_not_tell(rig: Rig) -> None:
    # One speaker's copy reads whole again, the other's cannot be read: the account was not seen
    # whole, so a fault on the unread side cannot be ruled out. The speaker unread is named.
    def wait(seconds: float) -> None:
        rig.site.stored[TARGET.ip] = WHOLE
        rig.site.stored.pop(PEER.ip, None)
        rig.clock.advance(seconds)

    outcome = rig.command(wait=wait)
    assert (outcome.attempt, outcome.refused) == (None, ())
    assert outcome.end is RepairEnd.UNTOLD
    assert outcome.unseen == (PEER,)
    assert rig.site.adopted == []


def test_could_not_tell_names_the_speakers_unread_exits_2_and_is_no_ok_envelope(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    rig.site.service_up = False
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert result.exit_code == 2, result.output
    assert result.stdout.splitlines()[-1] == (
        "result: could not tell: the read under the lock did not see the account whole "
        f"({TARGET.name} ({TARGET.device_id}), {PEER.name} ({PEER.device_id}))"
    )
    document = _envelope(_cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json"))
    assert document["ok"] is False
    found = document["data"]
    assert (found["result"], found["refused"]) == ("could-not-tell", [])
    assert found["unseen"] == [
        {"device_id": device.device_id, "name": device.name, "ip": device.ip} for device in (TARGET, PEER)
    ]


def test_a_speaker_moved_to_another_account_during_the_wait_is_refused(rig: Rig) -> None:
    # The first read found the speaker in the account; the read under the lock finds it reports
    # another. Its old account is not the one to repair now, and the new one was never waited for.
    speaker = rig.site.speakers[TARGET.ip]

    def wait(seconds: float) -> None:
        speaker.info = speaker.info.replace(ACCOUNT.encode(), OTHER_ACCOUNT.encode())
        rig.clock.advance(seconds)

    outcome = rig.command(wait=wait)
    assert outcome.end is RepairEnd.MOVED
    assert (outcome.attempt, outcome.refused, outcome.account) == (None, (), ACCOUNT)
    assert REPAIR_EXIT_CODES[outcome.end] == 1
    assert rig.site.adopted == []


def test_a_speaker_that_moved_says_to_run_repair_again(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The command line over the production runner, whose quiet wait is where the speaker moves.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    clock = FakeClock(NOW)
    speaker = rig.site.speakers[TARGET.ip]

    def wait(seconds: float) -> None:
        speaker.info = speaker.info.replace(ACCOUNT.encode(), OTHER_ACCOUNT.encode())
        clock.advance(seconds)

    def make_writer(settings: WatchdogSettings, /) -> RepairWriter | None:
        return writer_for(settings, transport=rig.site.transport())

    built = _factory(data, rig.site)

    def build() -> AppServices:
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=refuse_exit)
        opener = site_opener(transport=rig.site.transport(), clock=clock)
        run = repair_runner(open_site=opener, deadline=deadline, make_writer=make_writer, wait=wait)
        return dataclasses.replace(built(), run_repair=run)

    result = cli_runner.invoke(cli_mod.cli, ["repair", "--speaker", TARGET.device_id, "--json"], obj=build)
    assert result.exit_code == 1, result.output
    document = _envelope(result)
    # The account is shortened against both accounts the read under the lock knows.
    assert (document["ok"], document["data"]["result"], document["data"]["account"]) == (False, None, "...1000001")
    speaker.info = speaker.info.replace(OTHER_ACCOUNT.encode(), ACCOUNT.encode())
    text = cli_runner.invoke(cli_mod.cli, ["repair", "--speaker", TARGET.device_id], obj=build)
    assert text.exit_code == 1, text.output
    moved = "result: the speaker moved to another account during the wait; run repair again"
    assert text.stdout.splitlines()[-1] == moved
    assert rig.site.adopted == []


def _thin_at_3_and_5(tmp_path: Path) -> Rig:
    # The copy lacks buttons 3 and 5; a pass 200 s before the command arms the fault, so its
    # confirm hold ends 100 s into the command's quiet period, and both buttons have been faulty
    # since that pass.
    rig = Rig(site=account_site(), settings=load_watchdog_settings(_data(tmp_path)))
    rig.site.stored.update(dict.fromkeys(rig.site.stored, WHOLE))
    rig.run_pass(at=NOW - STEP_S)
    rig.site.stored.update(dict.fromkeys(rig.site.stored, stored_body(orion_rows(3, 5))))
    rig.run_pass(at=NOW - 200)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    return rig


def test_two_faulty_buttons_are_repaired_after_the_quiet_wait(tmp_path: Path) -> None:
    # The control for the next test: nothing happens during the wait, and both buttons are adopted.
    rig = _thin_at_3_and_5(tmp_path)
    outcome = rig.command()
    assert outcome.waited_s == QUIET_S
    assert outcome.end is RepairEnd.REPAIRED
    assert rig.site.adopted == [(TARGET.ip, 3), (TARGET.ip, 5)]


def test_a_button_a_pass_saw_healthy_during_the_wait_and_lost_again_is_not_repaired(tmp_path: Path) -> None:
    # While the command waits, button 3 is restored and a serve pass sees it healthy, then it is
    # deleted again on purpose: the copy lacks it, the speakers still hold it. Button 5 keeps the
    # speaker's fault confirmed, so only what the pass saw tells the delete from the old fault. The
    # command takes the pass's later view in, as a serve pass would, and refuses the young slot.
    rig = _thin_at_3_and_5(tmp_path)
    seen: list[int] = []

    def wait(seconds: float) -> None:
        if not seen:
            rig.site.stored.update(dict.fromkeys(rig.site.stored, stored_body(orion_rows(5))))
            seen.append(rig.clock.now() + 1)
            rig.run_pass(at=seen[0])
            rig.site.stored.update(dict.fromkeys(rig.site.stored, stored_body(orion_rows(3, 5))))
        rig.clock.advance(seconds)

    outcome = rig.command(wait=wait)
    assert rig.site.adopted == []
    assert outcome.end is RepairEnd.REFUSED
    assert set(_reasons(outcome)) == {RefusalReason.SLOT_NOT_CONFIRMED}


# --- G21: bound like serve ------------------------------------------------------------------------


def test_repair_command_waits_for_the_state_lock(rig: Rig) -> None:
    holder = rig.store()
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with holder.lock():
            held.set()
            release.wait(JOIN_S)

    helper = threading.Thread(target=hold)
    helper.start()
    assert held.wait(JOIN_S)
    written = rig.bytes()
    outcomes: list[RepairCommandOutcome] = []
    worker = threading.Thread(target=lambda: outcomes.append(rig.command()))
    try:
        worker.start()
        worker.join(timeout=WAITING_S)
        waited = worker.is_alive()
        untouched = rig.bytes() == written and rig.site.adopted == []
    finally:
        # A command that waits is let go here, so the test fails instead of hanging.
        release.set()
        helper.join(JOIN_S)
        worker.join(JOIN_S)
    assert waited, "repair did not wait for the state lock"
    assert untouched, "repair wrote while another process held the state lock"
    assert [outcome.saved for outcome in outcomes] == [True]
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_repair_command_honours_a_window_written_while_it_waited(rig: Rig) -> None:
    # While the command waits its quiet period, a pass (here: this wait) repairs the account and
    # saves its record: the command reads the window only under the lock, and refuses.
    store = rig.store()

    def wait(seconds: float) -> None:
        if rig.record() is None:
            with store.lock():
                state = store.load()
                records = {**state.account_repairs.records, ACCOUNT: _pending()}
                store.save(replace(state, account_repairs=replace(state.account_repairs, records=records)))
        rig.clock.advance(seconds)

    outcome = rig.command(wait=wait)
    assert rig.site.adopted == []
    assert RefusalReason.IN_WINDOW in _reasons(outcome)
    assert rig.record() == _pending()


def test_a_latched_account_repair_refuses_the_command(rig: Rig) -> None:
    store = rig.store()
    latch = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail="account ...0001, preset repair spread")
    with store.lock():
        state = store.load()
        store.save(replace(state, account_repairs=replace(state.account_repairs, latch=latch)))
    outcome = rig.command()
    # Each speaker's account-short finding is refused, both for the latch.
    assert set(_reasons(outcome)) == {RefusalReason.LATCHED}
    assert rig.site.adopted == []


def test_while_repair_runs_dry_serve_s_dry_run_record_refuses_a_dry_run_command(tmp_path: Path) -> None:
    # A dry account repair holds an account in its dry-run record's window, for the command too.
    rig = _armed(tmp_path, _data(tmp_path, live=False))
    record = replace(_pending(), result=RepairResult.DRY_RUN, pending_verify=(), after={})

    def dry(state: StoredState) -> StoredState:
        records = {**state.account_repairs.records, ACCOUNT: record}
        return replace(state, account_repairs=replace(state.account_repairs, records=records))

    rig.change(dry)
    outcome = rig.command(dry_run=True)
    assert RefusalReason.IN_WINDOW in _reasons(outcome)
    assert outcome.attempt is None


def test_repair_command_records_its_window_before_writing(rig: Rig) -> None:
    def killed(_seconds: float) -> None:
        raise SimulatedKill

    with pytest.raises(SimulatedKill):
        rig.command(settle=killed)
    record = rig.record()
    assert record is not None
    assert record.result is RepairResult.IN_PROGRESS
    assert rig.site.adopted == [(TARGET.ip, 3)]


# --- G25b and G27: the deadline -------------------------------------------------------------------


class _RepairFailedError(RuntimeError):
    """An ordinary failure inside the repair."""


def _ended_normally(_seconds: float) -> None:
    return None


def _killed(_seconds: float) -> None:
    raise SimulatedKill


def _failed(_seconds: float) -> None:
    raise _RepairFailedError


@pytest.mark.parametrize("settle", [_ended_normally, _killed, _failed], ids=["normally", "killed", "failed"])
def test_no_deadline_outlives_the_repair_command(rig: Rig, settle: Callable[[float], None]) -> None:
    with contextlib.suppress(SimulatedKill, _RepairFailedError):
        rig.command(settle=settle)
    assert len(rig.timers.timers) == 1
    assert rig.timers.running == 0
    assert rig.exits == []
    record = rig.record()
    assert record is not None
    # A kill or a failure in the settle leaves exactly the write-ahead record; the finally writes nothing.
    expected = RepairResult.IN_PROGRESS if settle is not _ended_normally else record.result
    assert record.result is expected


@dataclass
class _HungWriter:
    """A writer whose adopt blocks until the test lets it go, then sends the adopt for real."""

    real: RepairWriter
    blocked: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)

    @property
    def call_budget_s(self) -> float:
        return self.real.call_budget_s

    def adopt(self, write: RepairWrite) -> AdoptAttempt:
        self.blocked.set()
        self.release.wait(JOIN_S)
        return self.real.adopt(write)


def test_a_hung_repair_command_ends_at_the_pass_deadline(rig: Rig) -> None:
    real = writer_for(rig.settings, transport=rig.site.transport())
    assert real is not None
    writer = _HungWriter(real)
    worker = threading.Thread(target=lambda: rig.command(writer=writer), daemon=True)
    try:
        worker.start()
        assert writer.blocked.wait(JOIN_S)
        worker.join(timeout=WAITING_S)
        rig.timers.fire_all()
        assert rig.exits == [70]
    finally:
        writer.release.set()
        worker.join(JOIN_S)


# --- the command line -----------------------------------------------------------------------------


def _factory(
    data: dict[str, Any], site: FakeSite, *, store: Callable[[StateStore], StateStore] | None = None
) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        services = dataclasses.replace(build_testing(site=site, now=NOW), get_config=get_config)
        if store is None:
            return services
        opened, wrap = services.open_state_store, store

        def open_state_store(settings: WatchdogSettings, *, create: bool) -> StateStore:
            return wrap(opened(settings, create=create))

        return dataclasses.replace(services, open_state_store=open_state_store)

    return build


def _cli(
    cli_runner: CliRunner,
    rig: Rig,
    data: dict[str, Any],
    *args: str,
    store: Callable[[StateStore], StateStore] | None = None,
) -> Result:
    return cli_runner.invoke(cli_mod.cli, list(args), obj=_factory(data, rig.site, store=store))


def _envelope(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def test_repair_command_refuses_when_repair_is_disabled(cli_runner: CliRunner, tmp_path: Path) -> None:
    # Exit 78 exactly: the choice's own DISABLED refusal would end in 1.
    data = _data(tmp_path, enabled=False)
    rig = _armed(tmp_path, data)
    for args in (["repair", "--speaker", TARGET.device_id], ["repair", "--speaker", TARGET.device_id, "--dry-run"]):
        result = _cli(cli_runner, rig, data, *args)
        assert result.exit_code == 78, result.output
        assert f"Error: {REPAIR_OFF}" in result.stderr.splitlines()
    assert rig.site.adopted == []


def test_a_live_repair_asked_for_while_it_runs_dry_is_refused(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, live=False)
    rig = _armed(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert result.exit_code == 78, result.output
    assert f"Error: {repair_not_live((FindingKind.ACCOUNT_SHORT,))}" in result.stderr.splitlines()
    dry = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--dry-run", "--json")
    assert dry.exit_code == 0, dry.output
    assert _envelope(dry)["data"]["result"] == "dry-run"
    assert rig.site.adopted == []


#: Each preset writer's own switch, as the refusal names it.
_ACCOUNT_SWITCH = "[watchdog.repair.account] dry_run = false"
_SHORT_SWITCH = "[watchdog.repair.short] dry_run = false"


def _both_listed(tmp_path: Path, *, account_live: bool, short_live: bool) -> dict[str, Any]:
    data = _data(tmp_path, live=account_live)
    repair = data["watchdog"]["repair"]
    repair.update(kinds=["account-short", "short"], short={"dry_run": not short_live}, repair_budget_s=253)
    data["watchdog"]["intervals"]["pass_deadline_s"] = 450
    return data


def test_a_live_repair_with_neither_preset_writer_live_names_both_switches(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _both_listed(tmp_path, account_live=False, short_live=False)
    rig = _armed(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert result.exit_code == 78, result.output
    (line,) = [line for line in result.stderr.splitlines() if line.startswith("Error: ")]
    assert line == f"Error: {repair_not_live((FindingKind.ACCOUNT_SHORT, FindingKind.SHORT))}"
    assert _ACCOUNT_SWITCH in line
    assert _SHORT_SWITCH in line


@pytest.mark.parametrize(
    ("short_planned", "named"),
    [
        pytest.param(False, ("account-short", _ACCOUNT_SWITCH, _SHORT_SWITCH), id="account-short-planned-short-live"),
        pytest.param(True, ("short", _SHORT_SWITCH, _ACCOUNT_SWITCH), id="short-planned-account-live"),
    ],
)
def test_a_live_repair_whose_planned_kind_runs_dry_is_refused_and_saves_nothing(
    cli_runner: CliRunner, tmp_path: Path, short_planned: bool, named: tuple[str, str, str]
) -> None:
    # Each preset writer goes live on its own switch, so the load passes while one of them is live.
    # A repair the command plans of the other kind would only run dry: it is refused like a
    # dry configuration (exit 78), names that kind's switch and not the other's, and writes and
    # saves nothing.
    kind, switch, other = named
    data = _both_listed(tmp_path, account_live=short_planned, short_live=not short_planned)
    rig = _short_seen(tmp_path, data) if short_planned else _armed(tmp_path, data)
    path = rig.store().path
    before = path.read_bytes()
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json")
    assert result.exit_code == 78, result.output
    envelope = _envelope(result)
    assert (envelope["ok"], envelope["data"]["result"], envelope["data"]["saved"]) == (False, "not-live", False)
    detail = envelope["data"]["detail"]
    assert detail.startswith(f"the {kind} repair it planned runs dry: repair without --dry-run needs a live ")
    assert switch in detail
    assert other not in detail
    text = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert text.exit_code == 78, text.output
    assert text.stdout.splitlines()[-1] == f"result: refused: {detail}"
    assert path.read_bytes() == before
    assert (rig.site.adopted, rig.site.stored_presets) == ([], [])


def test_the_command_says_it_waits_for_the_state_lock(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    holder = rig.store()
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with holder.lock():
            held.set()
            release.wait(JOIN_S)

    helper = threading.Thread(target=hold)
    helper.start()
    assert held.wait(JOIN_S)
    results: list[Result] = []
    worker = threading.Thread(
        target=lambda: results.append(_cli(cli_runner, rig, data, "repair", "--speaker", TARGET.ip))
    )
    try:
        worker.start()
        worker.join(timeout=WAITING_S)
    finally:
        release.set()
        helper.join(JOIN_S)
        worker.join(JOIN_S)
    (result,) = results
    assert result.exit_code == 0, result.output
    lock = holder.path.with_name("state.json.lock")
    assert (
        f"waiting for the state lock {lock}: another process holds it (a serve pass or another watchdog command)"
    ) in result.stderr.splitlines()


def test_a_lock_held_past_the_bound_exits_2_changing_nothing(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The refusal's line as run_or_refuse_state and state_error_refusal word it.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    path = state_file(rig.settings.state)
    before = path.read_bytes()
    held: list[HeldElsewhere] = []

    def held_elsewhere(store: StateStore) -> StateStore:
        held.append(HeldElsewhere(store))
        return held[-1]

    try:
        result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json", store=held_elsewhere)
    finally:
        for store in held:
            store.__exit__(None, None, None)
    assert result.exit_code == 2, result.output
    lock = path.with_name("state.json.lock")
    message = f"the state lock {lock} stayed held for {state_lock_wait_s(rig.settings):g} s; nothing was changed"
    assert f"Error: {message}" in result.stderr.splitlines()
    error = _envelope(result)["error"]
    assert (error["kind"], error["message"]) == ("lock", message)
    assert path.read_bytes() == before
    assert rig.site.adopted == []


def test_without_a_state_file_it_exits_78_naming_the_path(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = Rig(site=account_site(), settings=load_watchdog_settings(data))
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json")
    assert result.exit_code == 78, result.output
    assert str(state_file(rig.settings.state)) in result.stderr
    assert _envelope(result)["error"]["kind"] == "config"


def test_a_corrupt_state_file_exits_2_and_is_left_for_serve(cli_runner: CliRunner, tmp_path: Path) -> None:
    # Found under the run, not by the settings check: a state refusal of its own kind, nothing written.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    path = state_file(rig.settings.state)
    path.write_bytes(b"not json")
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json")
    assert result.exit_code == 2, result.output
    error = _envelope(result)["error"]
    assert error["kind"] == "state"
    assert str(path) in error["message"]
    assert f"Error: {error['message']}" in result.stderr.splitlines()
    assert path.read_bytes() == b"not json"
    assert rig.site.adopted == []


def test_a_latch_refuses_the_command_until_repair_reset(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    store = rig.store()
    latch = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail="account ...0001, preset repair spread")
    with store.lock():
        state = store.load()
        store.save(replace(state, account_repairs=replace(state.account_repairs, latch=latch)))
    refused = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json")
    assert refused.exit_code == 1, refused.output
    assert {item["reason"] for item in _envelope(refused)["data"]["refused"]} == {"latched"}
    assert rig.site.adopted == []
    assert _cli(cli_runner, rig, data, "repair-reset").exit_code == 0
    repaired = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json")
    assert repaired.exit_code == 0, repaired.output
    found = _envelope(repaired)["data"]
    assert found["saved"] is True
    assert found["result"] == "not-verified"
    assert found["judged_from"] == NOW + QUIET_S + rig.judged_after_s()
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_a_refused_speaker_is_named_by_its_name_and_device_id(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The latch refuses each speaker's finding; the owner reads which speaker by its name.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    latch = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail="account ...0001, preset repair spread")
    rig.change(lambda state: replace(state, account_repairs=replace(state.account_repairs, latch=latch)))
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert result.exit_code == 1, result.output
    refused = [line for line in result.stdout.splitlines() if line.startswith("refused (")]
    assert refused == [
        f"refused (latched) for {device.name} ({device.device_id}): repair is latched off: {latch.detail}"
        for device in (TARGET, PEER)
    ]


def test_the_text_names_the_state_file_the_account_and_what_was_done(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--dry-run")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[:4] == [
        f"state file: {state_file(rig.settings.state)}",
        f"speaker: {TARGET.name} ({TARGET.device_id}), named as {TARGET.device_id}",
        "account: ...0001",
        f"waited {QUIET_S} s before the state lock",
    ]
    assert lines[4].startswith("result: dry-run: would adopt button 3")
    assert lines[-1] == "dry run: nothing was written or saved"


def test_a_live_repair_says_from_when_the_next_pass_judges_it(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.ip)
    assert result.exit_code == 0, result.output
    judged = shown_not_before(NOW + QUIET_S + rig.judged_after_s(), ZoneInfo("Europe/Vienna"))
    assert result.stdout.splitlines()[-1] == (
        f"state file saved: the next regular pass at or after {judged} judges this repair and reports it"
    )


def test_two_accounts_ending_alike_are_shown_by_the_ending_that_tells_them_apart(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # The state holds a repair of 2000001, which ends like 1000001 at the configured four characters.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)

    def other(state: StoredState) -> StoredState:
        repairs = AccountRepairs(records={OTHER_ACCOUNT: replace(_pending(), at=NOW - 7 * 86_400)}, views={})
        return replace(state, account_repairs=replace(repairs, views=state.account_repairs.views))

    rig.change(other)
    text = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--dry-run")
    assert "account: ...1000001" in text.stdout.splitlines()
    as_json = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--dry-run", "--json")
    assert _envelope(as_json)["data"]["account"] == "...1000001"


def test_the_speaker_given_loses_its_control_characters_and_who_is_found_is_named(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    given = TARGET.device_id[:4] + "\x1b[2J" + TARGET.device_id[4:].lower()
    # What is left of it names no speaker, and the output and the log line carry no escape.
    result = _cli(cli_runner, rig, data, "repair", "--speaker", given, "--dry-run", "--json")
    assert result.exit_code == 1, result.output
    found = _envelope(result)["data"]
    assert found["speaker"] == TARGET.device_id[:4] + "[2J" + TARGET.device_id[4:].lower()
    assert found["found"] == "unknown"
    clean = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id.lower(), "--dry-run", "--json")
    assert clean.exit_code == 0, clean.output
    named = _envelope(clean)["data"]
    assert (named["found"], named["device"]) == (
        "found",
        {"device_id": TARGET.device_id, "name": TARGET.name, "ip": TARGET.ip},
    )


def test_an_ambiguous_address_and_a_speaker_with_no_account_are_each_said_and_exit_1(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    rig.change(lambda state: _silent_remembered(_peer_remembered_at_the_target_s_address(state)))
    ambiguous = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.ip)
    assert ambiguous.exit_code == 1, ambiguous.output
    assert ambiguous.stdout.splitlines()[1:] == [
        f"speaker: {TARGET.ip}",
        f"result: refused: the address is more than one speaker's ({TARGET.name} ({TARGET.device_id}), "
        f"{PEER.name} ({PEER.device_id})); name it by its device id",
    ]
    silent = _cli(cli_runner, rig, data, "repair", "--speaker", SILENT.device_id)
    assert silent.exit_code == 1, silent.output
    assert silent.stdout.splitlines()[1:] == [
        f"speaker: {SILENT.name} ({SILENT.device_id}), named as {SILENT.device_id}",
        "result: it reports no account and its last-known-good records none: no account to repair",
    ]
    # Only an account found whole is "nothing to repair" (exit 0); a speaker with no account exits 1.
    assert "nothing to repair" not in silent.stdout
    assert rig.site.adopted == []


def test_nothing_to_repair_is_said_as_such_and_exits_0(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The account this read finds whole: nothing was refused, so the owner has nothing to act on.
    data = _data(tmp_path)
    rig = _healthy(tmp_path, data)
    for dry in ((), ("--dry-run",)):
        result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, *dry)
        assert result.exit_code == 0, result.output
        assert result.stdout.splitlines()[1:] == [
            f"speaker: {TARGET.name} ({TARGET.device_id}), named as {TARGET.device_id}",
            "account: ...0001",
            # No button is faulty, so there is no quiet period to wait for.
            "waited 0 s before the state lock",
            "result: nothing to repair: this read saw the account whole and found no account-short fault on it",
        ]
    assert rig.site.adopted == []


def test_nothing_to_repair_has_its_own_result_in_the_envelope(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _healthy(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json")
    assert result.exit_code == 0, result.output
    document = _envelope(result)
    assert document["ok"] is True
    found = document["data"]
    assert (found["result"], found["refused"], found["saved"]) == ("nothing-to-repair", [], False)


def test_an_attempt_the_service_refuses_exits_1(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The service answers the adopt with a refusal: nothing was written, so nothing was repaired.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    rig.site.adopt(TARGET.ip, status=409)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id, "--json")
    assert result.exit_code == 1, result.output
    found = _envelope(result)["data"]
    assert "nothing-written" in {item["reason"] for item in found["refused"]}
    assert found["judged_from"] is None
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_a_speaker_not_found_exits_1_and_says_so(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", "192.0.2.99", "--json")
    assert result.exit_code == 1, result.output
    document = _envelope(result)
    assert document["ok"] is False
    assert (document["data"]["found"], document["data"]["device"]) == ("unknown", None)


def test_a_speaker_named_by_its_name_is_not_found_and_told_to_use_its_device_id_or_address(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # The speaker is listed and answers, but a name is not what the command matches on: the
    # output says what it looked through, never that the speaker is absent or silent.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.name)
    assert result.exit_code == 1, result.output
    assert result.stdout.splitlines()[1:] == [
        f"speaker: {TARGET.name}",
        "result: not found: no speaker the service lists, the read reached or the last-known-good holds has that "
        "device id or address (name a speaker by its device id or its IP address)",
    ]
    assert rig.site.adopted == []


# --- how a run ends: its exit code and its envelope's result ---------------------------------------


def _ended_stopped(tmp_path: Path) -> RepairCommandOutcome:
    return _healthy(tmp_path).command(stopping=lambda: True)


def _ended_unknown(tmp_path: Path) -> RepairCommandOutcome:
    return _armed(tmp_path).command(speaker="192.0.2.99")


def _ended_ambiguous(tmp_path: Path) -> RepairCommandOutcome:
    rig = _armed(tmp_path)
    rig.change(_peer_remembered_at_the_target_s_address)
    return rig.command(speaker=TARGET.ip)


def _ended_no_account(tmp_path: Path) -> RepairCommandOutcome:
    rig = _armed(tmp_path)
    rig.change(_silent_remembered)
    return rig.command(speaker=SILENT.device_id)


def _ended_nothing(tmp_path: Path) -> RepairCommandOutcome:
    return _healthy(tmp_path).command()


def _ended_untold(tmp_path: Path) -> RepairCommandOutcome:
    rig = _armed(tmp_path)
    rig.site.service_up = False
    return rig.command()


def _ended_moved(tmp_path: Path) -> RepairCommandOutcome:
    rig = _armed(tmp_path)
    speaker = rig.site.speakers[TARGET.ip]

    def wait(seconds: float) -> None:
        speaker.info = speaker.info.replace(ACCOUNT.encode(), OTHER_ACCOUNT.encode())
        rig.clock.advance(seconds)

    return rig.command(wait=wait)


def _ended_latched(tmp_path: Path) -> RepairCommandOutcome:
    rig = _armed(tmp_path)
    latch = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail="account ...0001, preset repair spread")
    rig.change(lambda state: replace(state, account_repairs=replace(state.account_repairs, latch=latch)))
    return rig.command()


def _ended_service_refused(tmp_path: Path) -> RepairCommandOutcome:
    rig = _armed(tmp_path)
    rig.site.adopt(TARGET.ip, status=409)
    return rig.command()


def _ended_planned(tmp_path: Path) -> RepairCommandOutcome:
    return _armed(tmp_path).command(dry_run=True)


def _ended_repaired(tmp_path: Path) -> RepairCommandOutcome:
    return _armed(tmp_path).command()


@pytest.mark.parametrize(
    ("run", "end", "result", "code"),
    [
        (_ended_stopped, RepairEnd.STOPPED, None, 2),
        (_ended_unknown, RepairEnd.UNKNOWN, None, 1),
        (_ended_ambiguous, RepairEnd.AMBIGUOUS, None, 1),
        (_ended_no_account, RepairEnd.NO_ACCOUNT, None, 1),
        (_ended_nothing, RepairEnd.NOTHING, "nothing-to-repair", 0),
        (_ended_untold, RepairEnd.UNTOLD, "could-not-tell", 2),
        (_ended_moved, RepairEnd.MOVED, None, 1),
        (_ended_latched, RepairEnd.REFUSED, None, 1),
        (_ended_service_refused, RepairEnd.REFUSED, "refused", 1),
        (_ended_planned, RepairEnd.REPAIRED, "dry-run", 0),
        (_ended_repaired, RepairEnd.REPAIRED, "not-verified", 0),
    ],
    ids=[
        "stopped",
        "unknown",
        "ambiguous",
        "no-account",
        "nothing",
        "could-not-tell",
        "moved",
        "refused-by-the-choice",
        "refused-in-the-attempt",
        "planned",
        "repaired",
    ],
)
def test_each_end_has_its_exit_code_and_envelope_result(
    tmp_path: Path, run: Callable[[Path], RepairCommandOutcome], end: RepairEnd, result: str | None, code: int
) -> None:
    outcome = run(tmp_path)
    assert outcome.end is end
    assert REPAIR_EXIT_CODES[end] == code
    envelope = repair_envelope(outcome, speaker=SpeakerQuery.parse(TARGET.device_id), dry_run=False)
    assert envelope["data"]["result"] == result
    assert envelope["ok"] is (code == 0)


def test_every_end_has_an_exit_code() -> None:
    assert set(REPAIR_EXIT_CODES) == set(RepairEnd)


# --- a short fault ---------------------------------------------------------------------------------


def _short_data(tmp_path: Path) -> dict[str, Any]:
    # short listed and live, the account repair dry: the command is live through the short switch.
    data = _data(tmp_path, live=False)
    repair = data["watchdog"]["repair"]
    repair.update(kinds=["account-short", "short"], short={"dry_run": False}, repair_budget_s=253)
    data["watchdog"]["intervals"]["pass_deadline_s"] = 450
    return data


def _short_seen(tmp_path: Path, data: dict[str, Any], *, armed: bool = True) -> Rig:
    # Every copy whole on both passes; the target's button 3 goes after the first (armed) or after
    # both (no pass has seen it). Its own copy still holds it, so a store puts it back.
    rig = Rig(site=account_site(), settings=load_watchdog_settings(data))
    rig.site.stored.update(dict.fromkeys(rig.site.stored, WHOLE))
    rig.site.store_answers(TARGET.ip, presets={TARGET.ip: presets_body()})
    rig.run_pass(at=NOW - STEP_S)
    lacking = presets_body(tuple(p for p in SIX if p.slot != 3))
    if armed:
        rig.site.speakers[TARGET.ip].presets = lacking
    rig.run_pass(at=NOW - HOLD_S)
    rig.site.speakers[TARGET.ip].presets = lacking
    return rig


def test_a_short_only_account_waits_out_its_confirm_hold_then_stores(tmp_path: Path) -> None:
    rig = _short_seen(tmp_path, _short_data(tmp_path))
    rig.change(_armed_until(NOW + 250, FindingKind.SHORT))
    outcome = rig.command()
    assert outcome.waited_s == 250
    assert (rig.site.stored_presets, rig.site.adopted) == ([(TARGET.ip, 3)], [])
    assert outcome.attempt is not None
    assert outcome.attempt.outcome.result is RepairResult.NOT_VERIFIED


def test_a_short_no_pass_has_seen_is_refused_at_once_without_waiting(tmp_path: Path) -> None:
    rig = _short_seen(tmp_path, _short_data(tmp_path), armed=False)
    waits: list[float] = []
    outcome = rig.command(wait=waits.append)
    assert (outcome.waited_s, waits) == (0.0, [])
    assert [(refusal.reason, refusal.kind) for refusal in outcome.refused] == [
        (RefusalReason.NOT_CONFIRMED, FindingKind.SHORT)
    ]
    assert rig.site.stored_presets == []


def test_the_command_names_the_short_fault_it_refuses(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _short_data(tmp_path)
    rig = _short_seen(tmp_path, data, armed=False)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert result.exit_code == 1, result.output
    said = "the fault is not confirmed yet; a serve pass confirms it, and repair can be run after that"
    assert f"refused (not-confirmed) for {TARGET.name} ({TARGET.device_id}), short fault: {said}" in (
        result.stdout.splitlines()
    )


def test_nothing_to_repair_names_short_too_while_it_is_listed(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _short_data(tmp_path)
    rig = _healthy(tmp_path, data)
    result = _cli(cli_runner, rig, data, "repair", "--speaker", TARGET.device_id)
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-1] == (
        "result: nothing to repair: this read saw the account whole and found no account-short or short fault on it"
    )


# --- a repair serve has paused because a setting was changed at run time --------------------------

_REPAIR = ("repair", "--speaker", TARGET.device_id)
_REPAIRS = "messages.ntfy.repairs"


def _changes(rig: Rig) -> SettingsFile:
    return SettingsFile(state_file(rig.settings.state), clock=FixedClock(NOW))


def _paused_line(result: Result) -> str:
    (line,) = [line for line in result.stderr.splitlines() if line.startswith("Error: ")]
    return line


@pytest.mark.parametrize("dry", [(), ("--dry-run",)], ids=["live", "dry-run"])
def test_a_repair_a_changed_setting_pauses_is_refused_as_the_same_level_in_the_files_is(
    cli_runner: CliRunner, tmp_path: Path, dry: tuple[str, ...]
) -> None:
    # Without a notifier for its report, a repair that failed would never be told of.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    in_files = _data(tmp_path)
    in_files["watchdog"]["messages"] = {"ntfy": {"repairs": "never"}}
    before = rig.bytes()
    by_files = _cli(cli_runner, rig, in_files, *_REPAIR, *dry)
    _changes(rig).change(_REPAIRS, "never")
    result = _cli(cli_runner, rig, data, *_REPAIR, *dry)
    assert (result.exit_code, by_files.exit_code) == (78, 78), result.output
    line = _paused_line(result)
    assert "a changed setting" in line
    assert f"{_REPAIRS} is never (the configuration says on_error)" in line
    assert "`soundtouch-watchdog settings list`" in line
    assert f"`soundtouch-watchdog settings reset {_REPAIRS}`" in line
    # The files alone refuse in their own words, which name the files.
    assert "chang" not in _paused_line(by_files)
    assert (rig.site.adopted, rig.bytes()) == ([], before)


def test_a_refusal_the_files_give_reads_the_same_whatever_was_changed(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, live=False)
    rig = _armed(tmp_path, data)
    _changes(rig).change(_REPAIRS, "never")
    result = _cli(cli_runner, rig, data, *_REPAIR)
    assert result.exit_code == 78, result.output
    assert _paused_line(result) == f"Error: {repair_not_live((FindingKind.ACCOUNT_SHORT,))}"


def test_after_a_reset_the_repair_is_made_again(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    changes = _changes(rig)
    changes.change(_REPAIRS, "never")
    changes.change(_REPAIRS, None)
    result = _cli(cli_runner, rig, data, *_REPAIR)
    assert result.exit_code == 0, result.output
    assert len(rig.site.adopted) == 1


def test_a_change_that_pauses_no_preset_repair_refuses_none(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    changes = _changes(rig)
    changes.change("messages.ntfy.muted_kinds", ["wedged", "short"])
    changes.change("messages.ntfy.recoveries", "never")
    assert _cli(cli_runner, rig, data, *_REPAIR).exit_code == 0
    assert len(rig.site.adopted) == 1


def test_a_paused_short_repair_names_the_kind_and_every_change_behind_it(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _both_listed(tmp_path, account_live=True, short_live=True)
    rig = _short_seen(tmp_path, data)
    changes = _changes(rig)
    changes.change("messages.ntfy.muted_kinds", ["short"])
    # Changed as well, and no reason: the account-short repair and its report go on.
    changes.change("messages.ntfy.start", "never")
    result = _cli(cli_runner, rig, data, *_REPAIR)
    assert result.exit_code == 78, result.output
    line = _paused_line(result)
    assert "short is paused" in line
    assert "account-short" not in line
    assert 'messages.ntfy.muted_kinds is short (the configuration says "")' in line
    assert "messages.ntfy.start" not in line
    assert (rig.site.stored_presets, rig.site.adopted) == ([], [])


def test_a_repair_paused_by_two_changes_names_both(cli_runner: CliRunner, tmp_path: Path) -> None:
    # Undoing one of them would leave it paused.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    changes = _changes(rig)
    changes.change(_REPAIRS, "never")
    changes.change("messages.ntfy.alerts", "never")
    line = _paused_line(_cli(cli_runner, rig, data, *_REPAIR))
    assert "settings reset messages.ntfy.alerts`" in line
    assert f"settings reset {_REPAIRS}`" in line


@pytest.mark.parametrize("text", ["{", '{"format": 2, "settings": {"messages.ntfy.repairs": "never"}}'])
def test_a_damaged_or_newer_settings_file_leaves_the_files_to_judge(
    cli_runner: CliRunner, tmp_path: Path, text: str
) -> None:
    # As serve does: neither holds any change.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    path = state_file(rig.settings.state).with_name("settings.json")
    path.write_text(text, encoding="utf-8")
    assert _cli(cli_runner, rig, data, *_REPAIR).exit_code == 0
    assert len(rig.site.adopted) == 1
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("dry", [(), ("--dry-run",)], ids=["live", "dry-run"])
def test_changes_that_cannot_be_read_could_not_tell_and_nothing_is_repaired(
    cli_runner: CliRunner, tmp_path: Path, dry: tuple[str, ...]
) -> None:
    # serve goes on with the changes it last read, which only serve knows.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    state_file(rig.settings.state).with_name("settings.json").mkdir()
    before = rig.bytes()
    result = _cli(cli_runner, rig, data, *_REPAIR, "--json", *dry)
    assert result.exit_code == 2, result.output
    error = _envelope(result)["error"]
    assert error["kind"] == "store"
    assert "settings changed at run time could not be read" in error["message"]
    assert (rig.site.adopted, rig.bytes()) == ([], before)


class _ChangedAtSnapshot:
    """A state store during whose lock-free read, before the quiet wait, a setting is changed."""

    def __init__(self, inner: StateStore, change: Callable[[], object]) -> None:
        self._inner = inner
        self._change = change

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def snapshot(self) -> StoredState:
        self._change()
        return self._inner.snapshot()


def test_a_change_made_during_the_quiet_wait_stops_the_repair(cli_runner: CliRunner, tmp_path: Path) -> None:
    # The wait lasts minutes, in which serve takes the change up and pauses this repair.
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    before = rig.bytes()

    def changed(store: StateStore) -> StateStore:
        return cast("StateStore", _ChangedAtSnapshot(store, lambda: _changes(rig).change(_REPAIRS, "never")))

    result = _cli(cli_runner, rig, data, *_REPAIR, store=changed)
    assert result.exit_code == 78, result.output
    assert f"settings reset {_REPAIRS}`" in _paused_line(result)
    assert (rig.site.adopted, rig.bytes()) == ([], before)


def test_a_change_made_during_the_lock_wait_stops_the_repair(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    rig = _armed(tmp_path, data)
    before = rig.bytes()
    held: list[HeldElsewhere] = []

    def changed(_attempt: int) -> None:
        _changes(rig).change(_REPAIRS, "never")

    def held_elsewhere(store: StateStore) -> StateStore:
        held.append(HeldElsewhere(store, on_attempt=changed))
        return held[-1]

    try:
        result = _cli(cli_runner, rig, data, *_REPAIR, store=held_elsewhere)
    finally:
        for store in held:
            store.__exit__(None, None, None)
    assert result.exit_code == 78, result.output
    assert f"settings reset {_REPAIRS}`" in _paused_line(result)
    assert (rig.site.adopted, rig.bytes()) == ([], before)
