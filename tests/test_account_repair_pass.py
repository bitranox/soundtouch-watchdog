"""The account repair inside a watched pass: the real adapters, the in-process site and the real state file.

Every pass runs through ``run_pass`` with the ``FakeSite``, a fixed clock per pass, the file state
store in ``tmp_path`` and the production writer sending to the fake service. The account's copy
lacks button 3 while both speakers hold it, so ``account-short`` is found on both speakers. The
first pass arms the confirm hold; the pass one hold later confirms the fault and repairs it, and
the account's alert waits for the first regular pass old enough to judge the repair (the last
``verify_after_s``, 70 s): a repair that held then needs no alert, and one that did not hold alerts
with its report and its outcome. A recheck, or a regular pass too young to judge, neither judges
nor releases. While account repair is latched off, every digest says so.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import httpx2
import pytest
from message_levels import every_message

from soundtouch_watchdog.adapters.config.watchdog import (
    AccountRepairSettings,
    AlertSettings,
    Intervals,
    RepairSettings,
    StateSettings,
    WatchdogSettings,
    account_repair_policy,
    pass_config,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    OTHER_ACCOUNT,
    PEER,
    SERVICE,
    SIX,
    TARGET,
    account_site,
    add_other_account,
    orion_rows,
    presets_body,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.serve import SimulatedKill
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.account_repair import AccountRepairPorts
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, PassPorts, run_pass
from soundtouch_watchdog.composition import writer_for
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, AccountRepairs, LatchReason
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from soundtouch_watchdog.application.ports import StateStore

NOW = 1_790_519_400
HOLD_S = 300
STEP_S = 600
WHOLE = stored_body(orion_rows())
KEY = AlertKey(FindingKind.ACCOUNT_SHORT, TARGET.device_id)
PEER_KEY = AlertKey(FindingKind.ACCOUNT_SHORT, PEER.device_id)
STEP_LOGGER = "soundtouch_watchdog.application.watch_pass"


def _settings(tmp_path: Path, *, live: bool = True, enabled: bool = True) -> WatchdogSettings:
    return WatchdogSettings(
        service_url=SERVICE,
        # A live account repair is sized for all six buttons: 245 s, and the 441 s deadline that needs.
        intervals=Intervals(site_pass_s=STEP_S, pass_deadline_s=441),
        alerts=AlertSettings(site="home", confirm_hold_s=HOLD_S),
        messages=every_message(),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(
            enabled=enabled,
            dry_run=False,
            speaker_service_url=SERVICE,
            repair_budget_s=245,
            account=AccountRepairSettings(dry_run=not live),
        ),
    )


@dataclass
class Rig:
    """The account site, its settings, and every settle the writer's repair waited."""

    site: FakeSite
    settings: WatchdogSettings
    waited: list[float] = field(default_factory=list[float])

    def store(self) -> StateStore:
        return state_store_opener(clock=FixedClock(NOW))(self.settings, create=True)

    def run(
        self,
        *,
        at: int,
        kind: PassKind = PassKind.SITE,
        transport: httpx2.MockTransport | None = None,
        wait: Callable[[float], None] | None = None,
    ) -> PassOutcome:
        opener = site_opener(transport=transport or self.site.transport(), clock=FixedClock(at))
        writer = writer_for(self.settings, transport=self.site.transport())
        settle = wait or self.waited.append
        ports = None if writer is None else AccountRepairPorts(writer=writer, wait=settle, monotonic=ManualMonotonic())
        with opener(self.settings) as access:
            return run_pass(
                access,
                self.store(),
                kind=kind,
                config=pass_config(self.settings, notifiers=("email",)),
                ports=PassPorts(account_repair=ports),
            )

    def repairs(self) -> AccountRepairs:
        store = self.store()
        with store.lock():
            return store.load().account_repairs

    def save(self, repairs: AccountRepairs) -> None:
        store = self.store()
        with store.lock():
            store.save(replace(store.load(), account_repairs=repairs))


def _rig(tmp_path: Path, site: FakeSite | None = None, **settings: bool) -> Rig:
    return _primed(Rig(site=account_site() if site is None else site, settings=_settings(tmp_path, **settings)))


def _primed(rig: Rig) -> Rig:
    # A pass over the whole account takes every last-known-good; then the copy loses button 3.
    thin = dict(rig.site.stored)
    rig.site.stored.update(dict.fromkeys(thin, WHOLE))
    rig.run(at=NOW - STEP_S)
    rig.site.stored.update(thin)
    return rig


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return _rig(tmp_path)


def _body(outcome: PassOutcome) -> str:
    routed = outcome.routed["email"]
    return "" if routed.message is None else routed.message.body


def _record(rig: Rig) -> AccountRepairRecord:
    return rig.repairs().records[ACCOUNT]


def _confirmed_repair(rig: Rig) -> PassOutcome:
    # The first pass arms the confirm hold; the pass one hold later confirms the fault and repairs.
    first = rig.run(at=NOW)
    assert KEY not in first.folded.alerts
    assert rig.site.adopted == []
    return rig.run(at=NOW + HOLD_S)


# --- the repair pass ----------------------------------------------------------------------------


def test_a_confirmed_fault_is_repaired_once_and_its_alert_held(rig: Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    repaired = _confirmed_repair(rig)
    assert rig.site.adopted == [(TARGET.ip, 3)]
    assert rig.waited == [rig.settings.repair.settle_s]
    record = _record(rig)
    assert record.result is RepairResult.NOT_VERIFIED
    assert record.holds_alert
    assert {KEY, PEER_KEY}.isdisjoint(repaired.folded.alerts)
    assert repaired.account_reports == ()
    assert "account-short" not in _body(repaired)


def test_the_next_regular_pass_judges_a_repair_that_held_and_reports_it_without_an_alert(rig: Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    _confirmed_repair(rig)
    judged = rig.run(at=NOW + HOLD_S + STEP_S)
    assert _record(rig).result is RepairResult.HELD
    assert not _record(rig).holds_alert
    assert {KEY, PEER_KEY}.isdisjoint(judged.folded.alerts)
    assert [report.record.result for report in judged.account_reports] == [RepairResult.HELD]
    assert "Preset repairs:" in _body(judged)
    assert rig.site.adopted == [(TARGET.ip, 3)]


def test_a_repair_that_did_not_hold_alerts_on_the_next_regular_pass_with_its_report_and_note(rig: Rig) -> None:
    # The service takes the adopt and keeps the copy as it was.
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    judged = rig.run(at=NOW + HOLD_S + STEP_S)
    assert _record(rig).result is RepairResult.DID_NOT_HOLD
    assert rig.repairs().latch is not None
    assert KEY in judged.folded.alerts
    assert [report.record.result for report in judged.account_reports] == [RepairResult.DID_NOT_HOLD]
    body = _body(judged)
    assert "Preset repairs:" in body
    assert "      Repair: the preset repair did-not-hold: the service's copy does not hold every written button" in body
    assert "Automatic preset repair is latched off since" in body
    assert TARGET.device_id not in body.split("Fix:")[0].split("Repair:", 1)[1]


def test_a_recheck_after_the_repair_neither_judges_nor_releases_the_held_alert(rig: Rig) -> None:
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    rechecked = rig.run(at=NOW + HOLD_S + 90, kind=PassKind.RECHECK)
    record = _record(rig)
    assert record.result is RepairResult.NOT_VERIFIED
    assert record.pending_verify
    assert record.holds_alert
    assert {KEY, PEER_KEY}.isdisjoint(rechecked.folded.alerts)
    assert rechecked.account_reports == ()


def test_a_restart_30_s_after_the_repair_keeps_the_hold_until_a_pass_old_enough_to_judge(rig: Rig) -> None:
    # A new serve's first pass is regular but too young to judge: the hold stands until one can.
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    early = rig.run(at=NOW + HOLD_S + 30)
    record = _record(rig)
    assert record.holds_alert
    assert record.pending_verify
    assert {KEY, PEER_KEY}.isdisjoint(early.folded.alerts)
    judged = rig.run(at=NOW + HOLD_S + 30 + STEP_S)
    assert not _record(rig).holds_alert
    assert _record(rig).result is RepairResult.DID_NOT_HOLD
    assert KEY in judged.folded.alerts


def test_passes_60_s_apart_hold_two_passes_and_the_alert_carries_the_outcome(rig: Rig) -> None:
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    young = rig.run(at=NOW + HOLD_S + 60)
    assert _record(rig).holds_alert
    assert {KEY, PEER_KEY}.isdisjoint(young.folded.alerts)
    judged = rig.run(at=NOW + HOLD_S + 120)
    assert not _record(rig).holds_alert
    assert KEY in judged.folded.alerts
    assert "      Repair: the preset repair did-not-hold:" in _body(judged)


def test_a_judging_pass_that_leaves_the_repair_not_verified_releases_the_alert_with_that_outcome(rig: Rig) -> None:
    # The target was judged; the peer, still pending, does not answer the judging pass.
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    rig.save(replace(rig.repairs(), records={ACCOUNT: replace(_record(rig), pending_verify=(PEER.device_id,))}))
    rig.site.speakers[PEER.ip].reachable = False
    judged = rig.run(at=NOW + HOLD_S + STEP_S)
    record = _record(rig)
    assert record.result is RepairResult.NOT_VERIFIED
    assert record.pending_verify == (PEER.device_id,)
    assert not record.holds_alert
    assert KEY in judged.folded.alerts
    said = f"{PEER.name} is not judged yet: not read with the service's copy since the repair"
    assert f"      Repair: the preset repair not-verified: {said}" in _body(judged)


# --- dry run, and repair off --------------------------------------------------------------------


def test_the_shipped_account_dry_run_keeps_the_policy_dry_under_a_live_master(tmp_path: Path) -> None:
    settings = _settings(tmp_path, live=False)
    assert settings.repair.dry_run is False
    policy = account_repair_policy(settings)
    assert (policy.enabled, policy.dry_run) == (True, True)


def test_a_dry_run_plans_once_and_holds_its_window(tmp_path: Path) -> None:
    rig = _rig(tmp_path, live=False)
    repaired = _confirmed_repair(rig)
    assert _record(rig).result is RepairResult.DRY_RUN
    assert not _record(rig).holds_alert
    assert KEY in repaired.folded.alerts
    at = _record(rig).at
    rig.run(at=NOW + HOLD_S + STEP_S)
    assert _record(rig).at == at
    assert rig.site.adopted == []


def test_with_account_repair_off_a_pass_keeps_no_account_state(tmp_path: Path) -> None:
    rig = _rig(tmp_path, enabled=False)
    rig.run(at=NOW)
    rig.run(at=NOW + HOLD_S)
    assert rig.repairs() == AccountRepairs.empty()
    assert rig.site.adopted == []


# --- what the step keeps -------------------------------------------------------------------------


def test_a_record_left_in_progress_is_latched_interrupted_by_the_next_pass(rig: Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    _confirmed_repair(rig)
    record = replace(
        _record(rig), result=RepairResult.IN_PROGRESS, pending_verify=(), before={}, after={}, holds_alert=False
    )
    rig.save(replace(rig.repairs(), records={ACCOUNT: record}))
    rig.run(at=NOW + HOLD_S + STEP_S)
    latch = rig.repairs().latch
    assert latch is not None
    assert latch.reason is LatchReason.INTERRUPTED
    assert _record(rig).result is RepairResult.INTERRUPTED


def test_a_repair_killed_in_its_settle_is_named_for_every_speaker_by_the_next_pass(rig: Rig) -> None:
    # The kill lands after the write-ahead save and the adopt, before the record of how the repair
    # ended: the next pass has only the write-ahead record, which read no presets, to name from.
    rig.site.adopt(TARGET.ip)
    rig.run(at=NOW)

    def kill(_seconds: float) -> None:
        raise SimulatedKill

    with pytest.raises(SimulatedKill):
        rig.run(at=NOW + HOLD_S, wait=kill)
    assert _record(rig).result is RepairResult.IN_PROGRESS
    body = _body(rig.run(at=NOW + HOLD_S + STEP_S))
    notes = [line for line in body.splitlines() if line.startswith("      Repair: ")]
    assert len(notes) == 2
    assert all("the preset repair interrupted" in note for note in notes)
    for speaker in (TARGET, PEER):
        assert f"    {speaker.name}: before not kept, the repair was interrupted; after not judged" in body


def test_a_plan_no_budget_carries_says_so_and_what_to_raise_on_its_alert(tmp_path: Path) -> None:
    # One speaker at a time, the account's two addresses are re-read in two waves: 155 s for one
    # button, above the whole 150 s budget, so no pass ever carries it.
    base = _settings(tmp_path, live=False)
    settings = base.model_copy(
        update={
            "timeouts": base.timeouts.model_copy(update={"max_parallel": 1}),
            "repair": base.repair.model_copy(update={"repair_budget_s": 150}),
        }
    )
    rig = _primed(Rig(site=account_site(), settings=settings))
    rig.run(at=NOW)
    body = _body(rig.run(at=NOW + HOLD_S))
    assert rig.site.adopted == []
    said = (
        "      Repair: not repaired (budget-too-small): needs 155 s (what the live repair reserves), more than "
        "the whole repair budget (150 s): repair cannot run on this account; raise repair.repair_budget_s to cover it"
    )
    assert said in body


def test_a_reported_record_of_an_account_gone_is_pruned_once_its_window_ended(rig: Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    _confirmed_repair(rig)
    gone = replace(_record(rig), reported=True, pending_verify=(), result=RepairResult.HELD, holds_alert=False)
    rig.save(replace(rig.repairs(), records={"9000009": gone, ACCOUNT: _record(rig)}))
    window_s = rig.settings.repair.window_s
    rig.run(at=gone.at + window_s + 1)
    assert "9000009" not in rig.repairs().records
    assert ACCOUNT in rig.repairs().records


def test_a_refused_re_read_that_saw_the_account_change_restarts_its_quiet_period(rig: Rig) -> None:
    # The peer's button 5 changes between the pass's read and the repair's re-read: the precondition
    # refuses, and the view takes the re-read, so the quiet period runs from this pass.
    rig.run(at=NOW)
    changed = presets_body(tuple(replace(p, name="Other") if p.slot == 5 else p for p in SIX))
    reads: list[int] = []
    base = rig.site.transport()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == PEER.ip and request.url.path.endswith("/presets"):
            reads.append(1)
            if len(reads) == 2:
                rig.site.speakers[PEER.ip].presets = changed
        return base.handle_request(request)

    refused = rig.run(at=NOW + HOLD_S, transport=httpx2.MockTransport(handler))
    assert rig.site.adopted == []
    assert rig.repairs().views[ACCOUNT].quiet_since == NOW + HOLD_S
    assert KEY in refused.folded.alerts


def test_a_refused_attempt_is_logged_once_by_the_repair_that_ended_it(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    # The peer's button 5 changes between the pass's read and the repair's re-read.
    rig.run(at=NOW)
    changed = presets_body(tuple(replace(p, name="Other") if p.slot == 5 else p for p in SIX))
    reads: list[int] = []
    base = rig.site.transport()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == PEER.ip and request.url.path.endswith("/presets"):
            reads.append(1)
            if len(reads) == 2:
                rig.site.speakers[PEER.ip].presets = changed
        return base.handle_request(request)

    with caplog.at_level(logging.INFO):
        rig.run(at=NOW + HOLD_S, transport=httpx2.MockTransport(handler))
    ended = [r for r in caplog.records if r.getMessage().startswith(f"account repair from {TARGET.name}")]
    assert len(ended) == 1
    assert "refused" in ended[0].getMessage()
    step = [r.getMessage() for r in caplog.records if r.name == STEP_LOGGER and "refused" in r.getMessage()]
    assert not any(TARGET.device_id in message and "account repair refused" in message for message in step)


def test_every_refusal_of_the_choice_is_logged_by_the_step(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=STEP_LOGGER):
        rig.run(at=NOW)
    refused = [r.getMessage() for r in caplog.records if r.getMessage().startswith("account repair refused")]
    assert refused == [
        f"account repair refused (not-confirmed) for {TARGET.device_id}: the fault is not confirmed yet",
        f"account repair refused (not-confirmed) for {PEER.device_id}: the fault is not confirmed yet",
    ]


# --- one account ending per message ---------------------------------------------------------------


def test_every_part_of_one_message_shows_an_account_by_one_ending(rig: Rig) -> None:
    # A reported record of account 2000001 (a speaker that moved away, kept until its window ends)
    # ends like the site's account 1000001, so the pass shows every account by all seven
    # characters: the alert's group label must use that ending too, not one sized over the site
    # alone.
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    moved = replace(_record(rig), reported=True, pending_verify=(), result=RepairResult.HELD, holds_alert=False)
    rig.save(replace(rig.repairs(), records={**rig.repairs().records, "2000001": moved}))
    judged = rig.run(at=NOW + HOLD_S + STEP_S)
    assert KEY in judged.folded.alerts
    body = _body(judged)
    assert "Preset repairs:" in body
    assert "Account ...1000001" in body
    assert set(re.findall(r"\.\.\.[0-9]+", body)) == {"...1000001"}


def test_an_account_pruned_in_the_pass_still_sets_the_one_ending_of_its_message(rig: Rig) -> None:
    # The same reported record of account 2000001, its window ended: the judging pass prunes it.
    # The latch the pass sets, the report and the digest's labels all name account 1000001, and
    # each must show it with the one width the pass started with, the pruned account included.
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    judged_at = NOW + HOLD_S + STEP_S
    moved = replace(_record(rig), reported=True, pending_verify=(), result=RepairResult.HELD, holds_alert=False)
    ended = replace(moved, at=judged_at - rig.settings.repair.window_s - 1)
    rig.save(replace(rig.repairs(), records={**rig.repairs().records, "2000001": ended}))
    judged = rig.run(at=judged_at)
    assert "2000001" not in rig.repairs().records
    latch = rig.repairs().latch
    assert latch is not None
    assert "...1000001" in latch.detail
    body = _body(judged)
    assert "Account ...1000001" in body
    assert set(re.findall(r"\.\.\.[0-9]+", body)) == {"...1000001"}


# --- a clock stepped back --------------------------------------------------------------------------


def test_a_clock_stepped_back_releases_the_hold_on_the_first_pass_that_can_judge_with_repair_off(
    tmp_path: Path,
) -> None:
    # The host clock steps back an hour after the repair, and account repair is switched off
    # meanwhile. The repair's time, now ahead of the clock, is counted from the next regular pass,
    # so the first pass at least one judging age later judges it and releases the alert; counted
    # from itself, it would hold the alert until the clock caught up with it again, an hour later.
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    repaired_at = _record(rig).at
    rig.settings = _settings(tmp_path, enabled=False)
    back = repaired_at - 3600
    stepped = rig.run(at=back)
    assert (_record(rig).at, _record(rig).counts_from) == (repaired_at, back)
    assert _record(rig).holds_alert
    assert {KEY, PEER_KEY}.isdisjoint(stepped.folded.alerts)
    judged = rig.run(at=back + STEP_S)
    assert not _record(rig).holds_alert
    assert _record(rig).result is RepairResult.DID_NOT_HOLD
    assert KEY in judged.folded.alerts


# --- the latch said once per message ---------------------------------------------------------------


def test_a_latched_pass_says_why_repair_is_latched_off_once_in_its_message(rig: Rig) -> None:
    # Every alert of the account, its repair report and the digest's latch line each named the
    # latch; the message says why once, in the latch line every digest of a latched pass carries,
    # and the alert notes and the report point at it.
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    judged = rig.run(at=NOW + HOLD_S + STEP_S)
    latch = rig.repairs().latch
    assert latch is not None
    assert KEY in judged.folded.alerts
    assert judged.account_reports
    body = _body(judged)
    assert body.count(latch.detail) == 1
    (line,) = [line for line in body.splitlines() if latch.detail in line]
    assert line.startswith("Automatic preset repair is latched off since")
    notes = [line for line in body.splitlines() if line.startswith("      Repair: ")]
    assert len(notes) == 2
    assert all("preset repair is latched off" in note for note in notes)
    assert "Preset repair: latched off until `soundtouch-watchdog repair-reset`" in body


def test_a_reset_latch_leaves_the_repair_note_on_the_alerts_while_the_repair_s_window_is_open(rig: Rig) -> None:
    # The window still keeps the account from a new repair after the latch is reset, so the alert
    # still says why repair did not put the fault right; with no cooldown every pass alerts.
    rig.settings = rig.settings.model_copy(
        update={"alerts": AlertSettings(site="home", confirm_hold_s=HOLD_S, cooldown_s=0, min_interval_s=0)}
    )
    rig.site.adopt(TARGET.ip)
    _confirmed_repair(rig)
    rig.run(at=NOW + HOLD_S + STEP_S)
    rig.save(rig.repairs().latch_reset())
    later = rig.run(at=NOW + HOLD_S + 2 * STEP_S)
    assert rig.repairs().latch is None
    assert KEY in later.folded.alerts
    notes = [line for line in _body(later).splitlines() if line.startswith("      Repair: ")]
    assert (
        notes
        == ["      Repair: the preset repair did-not-hold: the service's copy does not hold every written button"] * 2
    )


# --- a kill in a second account's settle -----------------------------------------------------------


def test_a_released_hold_survives_a_kill_in_another_account_s_settle(tmp_path: Path) -> None:
    # Pass N releases the held alert of the account repaired before (its peer still unjudged, so
    # not-verified) and is killed in the settle of the other account's repair. The write-ahead it
    # saved must keep that hold, so the next pass releases it again and the alert, when it goes
    # out, says what the repair came to.
    site = account_site()
    other_target, _ = add_other_account(site)
    rig = _rig(tmp_path, site=site)
    rig.site.adopt(TARGET.ip)
    rig.site.adopt(other_target)
    _confirmed_repair(rig)
    (first,) = rig.repairs().records
    assert first == ACCOUNT
    rig.save(replace(rig.repairs(), records={ACCOUNT: replace(_record(rig), pending_verify=(PEER.device_id,))}))
    rig.site.speakers[PEER.ip].reachable = False

    def kill(_seconds: float) -> None:
        raise SimulatedKill

    with pytest.raises(SimulatedKill):
        rig.run(at=NOW + HOLD_S + STEP_S, wait=kill)
    assert rig.repairs().records[OTHER_ACCOUNT].result is RepairResult.IN_PROGRESS
    assert _record(rig).holds_alert
    after = rig.run(at=NOW + HOLD_S + 2 * STEP_S)
    assert KEY in after.folded.alerts
    said = f"{PEER.name} is not judged yet: not read with the service's copy since the repair"
    assert f"      Repair: the preset repair not-verified: {said}" in _body(after)
