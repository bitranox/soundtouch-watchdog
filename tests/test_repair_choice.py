"""Choosing the one account repair of a pass for M3, and every reason a finding is not planned.

Each test drives ``choose_repair`` with every OTHER check satisfied (repair switched on, a key the
fold confirms, an account view whose faulty slot is older than the confirm hold, a peer holding the
same station, the registry at the configured host), so the one check under test is what refuses.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    NOW,
    PEER,
    SERVICE,
    SIX,
    STREAMS,
    TARGET,
    account_view,
    orion_row,
    speaker_reading,
    with_slot_times,
)
from soundtouch_watchdog.domain.account_repair import AccountRepairPolicy, AccountRepairRecord, AccountRepairs
from soundtouch_watchdog.domain.account_view import RepairInputs, observe_accounts
from soundtouch_watchdog.domain.classify import classify_speaker
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.locations import ORION_BASE_PATH
from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope
from soundtouch_watchdog.domain.readings import (
    BmxService,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerReading,
)
from soundtouch_watchdog.domain.repair import RepairPlan
from soundtouch_watchdog.domain.repair_choice import RepairChoice, choose_repair
from soundtouch_watchdog.domain.repair_types import (
    RefusalReason,
    RepairPlanSettings,
    RepairResult,
    ServiceOrigin,
)
from soundtouch_watchdog.domain.watch import AlertKey, Baseline, KeyState, WatchState

TOLERANCE_S = WatchdogSettings().clock_tolerance_s
ORIGIN = ServiceOrigin.of_url(SERVICE)
assert ORIGIN is not None
SETTINGS = RepairPlanSettings(speaker_service=ORIGIN, kinds=frozenset({FindingKind.ACCOUNT_SHORT}))
HOLD_S = 300
WINDOW_S = 6 * 3600
REGISTRY = (BmxService("LOCAL_INTERNET_RADIO", f"{SERVICE}{ORION_BASE_PATH}"),)
LIVE = AccountRepairPolicy(enabled=True, dry_run=False, window_s=WINDOW_S, plan=SETTINGS, ending_chars=4)
ALERTS = AlertPolicy(
    thresholds=dict.fromkeys(FindingKind, 1),
    cooldown_s=3600,
    confirm_hold_s=HOLD_S,
    unreachable_scope=UnreachableScope.SPEAKER,
)


def _short(reading: SpeakerReading) -> Finding:
    found = [
        f
        for f in classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
        if f.kind is FindingKind.ACCOUNT_SHORT
    ]
    assert len(found) == 1, found
    return found[0]


READINGS = (speaker_reading(TARGET), speaker_reading(PEER))
FINDINGS = tuple(_short(r) for r in READINGS)
#: Each key armed by an earlier pass and due now: the fold confirms it on this pass.
DUE = {AlertKey.of(f): replace(KeyState.first(f, now=NOW - HOLD_S), confirm_at=NOW - 1) for f in FINDINGS}
VIEW = account_view(at=NOW - 600, slot_since={TARGET.device_id: {3: NOW - HOLD_S}, PEER.device_id: {3: NOW - HOLD_S}})
WATCH = WatchState(
    keys=DUE,
    baselines={
        d.device_id: Baseline(device=d, account=ACCOUNT, presets=SIX, taken_at=NOW - 3600) for d in (TARGET, PEER)
    },
    last_seen={},
)
REPAIRS = AccountRepairs(records={}, views={ACCOUNT: VIEW})


def _choose(
    *,
    watch: WatchState = WATCH,
    repairs: AccountRepairs = REPAIRS,
    policy: AccountRepairPolicy = LIVE,
    findings: tuple[Finding, ...] = FINDINGS,
    only_account: str | None = None,
    alerts: AlertPolicy = ALERTS,
) -> RepairChoice:
    inputs = RepairInputs(
        findings=findings,
        site=SiteReading(ServiceReading(ServiceStatus.UP, registry=REGISTRY), speakers=READINGS),
        watch=watch,
        repairs=repairs,
        now=NOW,
    )
    return choose_repair(inputs, policy=policy, alerts=alerts, ending_width=4, only_account=only_account)


def _reasons(choice: RepairChoice) -> list[tuple[str, RefusalReason]]:
    return [(r.subject, r.reason) for r in choice.refused]


# --- the one plan, and one repair per pass (G7b) --------------------------------------------------


def test_plans_the_first_speaker_and_refuses_the_rest_one_per_pass() -> None:
    choice = _choose()
    assert isinstance(choice.plan, RepairPlan)
    assert (choice.plan.account, choice.plan.target, choice.plan.quiet_view) == (ACCOUNT, TARGET, VIEW)
    assert _reasons(choice) == [(PEER.device_id, RefusalReason.ONE_PER_PASS)]
    # The refusal goes into the pass's log line; the account shows by its ending only.
    assert choice.refused[0].detail == "one repair per pass: account ...0001 is repaired on this one"


def test_only_account_skips_every_other_account() -> None:
    assert _choose(only_account="1000002") == RepairChoice(plan=None, refused=())


# --- each refusal, with every other check satisfied -----------------------------------------------


def _first_refusal(choice: RepairChoice) -> RefusalReason:
    assert choice.plan is None, choice.plan
    return choice.refused[0].reason


def test_switched_off_or_no_service_set_refuses_disabled() -> None:
    assert _first_refusal(_choose(policy=replace(LIVE, enabled=False))) is RefusalReason.DISABLED
    assert _first_refusal(_choose(policy=replace(LIVE, plan=None))) is RefusalReason.DISABLED


def test_the_latch_and_the_window_refuse_before_confirmation_is_asked() -> None:
    unconfirmed = replace(WATCH, keys={})
    latched = replace(AccountRepairs.replaced(at=NOW - 60), views={ACCOUNT: VIEW})
    assert _first_refusal(_choose(watch=unconfirmed, repairs=latched)) is RefusalReason.LATCHED
    recent = AccountRepairRecord(
        at=NOW - 60,
        result=RepairResult.HELD,
        target=TARGET.device_id,
        writes=(),
        before={},
        after={},
        pending_verify=(),
        detail="",
        reported=True,
    )
    windowed = replace(REPAIRS, records={ACCOUNT: recent})
    assert _first_refusal(_choose(watch=unconfirmed, repairs=windowed)) is RefusalReason.IN_WINDOW


def test_a_key_the_fold_does_not_confirm_refuses_not_confirmed() -> None:
    # Armed by an earlier pass, its hold not over yet: the fold would not alert on this pass.
    held = {key: replace(state, confirm_at=NOW + 1) for key, state in DUE.items()}
    assert _first_refusal(_choose(watch=replace(WATCH, keys=held))) is RefusalReason.NOT_CONFIRMED


def test_a_fault_back_inside_its_alert_cooldown_refuses_until_the_cooldown_ends() -> None:
    # Its alert and its recovery went out; the fault came back inside the cooldown of that alert,
    # so the fold sends no alert for it before the cooldown is over, and no repair runs without
    # one. "Not confirmed yet" would hide that the wait has a known end: 599 s into a 3600 s
    # cooldown, it ends 3001 s from now.
    quiet = {key: replace(state, streak=0, confirm_at=None, last_alert_at=NOW - 599) for key, state in DUE.items()}
    choice = _choose(watch=replace(WATCH, keys=quiet))
    assert _first_refusal(choice) is RefusalReason.IN_COOLDOWN
    # One second into the minute 15:15, so the first whole minute at or after the end is the next.
    assert (
        choice.refused[0].detail
        == "the fault came back inside the alert cooldown, which ends at 2026-09-27 15:16 UTC (in 3001 s); "
        "a repair can come one confirm hold (300 s) after that"
    )


@pytest.mark.parametrize(
    ("keys", "threshold"),
    [
        # A new fault, below a threshold of two passes.
        ({}, 2),
        # Armed by an earlier pass, its confirm hold not over yet.
        ({key: replace(state, confirm_at=NOW + 1) for key, state in DUE.items()}, 1),
    ],
    ids=["below-its-threshold", "inside-its-hold"],
)
def test_a_key_merely_not_due_yet_keeps_not_confirmed(keys: dict[AlertKey, KeyState], threshold: int) -> None:
    thresholds = dict.fromkeys(FindingKind, 1)
    thresholds[FindingKind.ACCOUNT_SHORT] = threshold
    choice = _choose(watch=replace(WATCH, keys=keys), alerts=replace(ALERTS, thresholds=thresholds))
    assert _first_refusal(choice) is RefusalReason.NOT_CONFIRMED
    assert choice.refused[0].detail == "the fault is not confirmed yet"


def test_an_account_not_read_whole_since_the_fault_refuses_not_quiet() -> None:
    assert _first_refusal(_choose(repairs=AccountRepairs.empty())) is RefusalReason.NOT_QUIET


def test_not_quiet_names_the_speakers_that_kept_the_account_from_being_read_whole() -> None:
    # The owner can go and look at the speaker that did not answer.
    silent = SpeakerReading(READINGS[1].device, reachable=False, error="timed out")
    inputs = RepairInputs(
        findings=FINDINGS[:1],
        site=SiteReading(ServiceReading(ServiceStatus.UP, registry=REGISTRY), speakers=(READINGS[0], silent)),
        watch=WATCH,
        repairs=AccountRepairs.empty(),
        now=NOW,
    )
    refusal = choose_repair(inputs, policy=LIVE, alerts=ALERTS, ending_width=4).refused[0]
    assert refusal.reason is RefusalReason.NOT_QUIET
    assert refusal.detail == (
        f"the account was not read whole since the fault ({READINGS[1].device.name} not read well enough to judge)"
    )


def test_a_slot_faulty_for_less_than_the_hold_refuses_the_plan() -> None:
    young = with_slot_times(VIEW, {TARGET.device_id: {3: NOW - HOLD_S + 1}})
    choice = _choose(repairs=replace(REPAIRS, views={ACCOUNT: young}))
    assert _first_refusal(choice) is RefusalReason.SLOT_NOT_CONFIRMED
    assert "3" in choice.refused[0].detail


def test_a_slot_healed_on_a_part_read_and_lost_again_waits_its_hold_anew() -> None:
    # Pass N reads the target with button 3 back (the owner restored it) while the peer sleeps;
    # pass N+1 reads both with button 3 gone from the copy again, as a deliberate delete looks
    # before it reaches the speakers. The old slot time must not let that through.
    healed = replace(READINGS[0], stored_rows=tuple(orion_row(slot, s) for slot, s in enumerate(STREAMS, start=1)))
    silent = SpeakerReading(PEER, reachable=False, error="timed out")
    old = with_slot_times(VIEW, {d.device_id: {3: NOW - 3600} for d in (TARGET, PEER)})
    part = RepairInputs(
        findings=(),
        site=SiteReading(ServiceReading(ServiceStatus.UP, registry=REGISTRY), speakers=(healed, silent)),
        watch=WATCH,
        repairs=replace(REPAIRS, views={ACCOUNT: old}),
        now=NOW - 600,
    )
    whole = RepairInputs(
        findings=FINDINGS,
        site=SiteReading(ServiceReading(ServiceStatus.UP, registry=REGISTRY), speakers=READINGS),
        watch=WATCH,
        repairs=observe_accounts(part),
        now=NOW,
    )
    choice = choose_repair(replace(whole, repairs=observe_accounts(whole)), policy=LIVE, alerts=ALERTS, ending_width=4)
    assert choice.plan is None
    assert _reasons(choice) == [
        (TARGET.device_id, RefusalReason.SLOT_NOT_CONFIRMED),
        (PEER.device_id, RefusalReason.SLOT_NOT_CONFIRMED),
    ]


def test_a_slot_the_view_has_no_time_for_refuses_the_plan() -> None:
    untimed = with_slot_times(VIEW, {})
    assert _first_refusal(_choose(repairs=replace(REPAIRS, views={ACCOUNT: untimed}))) is (
        RefusalReason.SLOT_NOT_CONFIRMED
    )


def test_a_speaker_with_no_account_refuses_no_account() -> None:
    stranger = Finding(FindingKind.ACCOUNT_SHORT, "F0F000000009", "Speaker 9", "button(s) 3")
    assert _first_refusal(_choose(findings=(stranger,))) is RefusalReason.NO_ACCOUNT


def test_a_silent_peer_known_only_by_its_last_known_good_refuses_account_not_read() -> None:
    # The peer did not answer, so only its last-known-good names its account; leaving it out of
    # the account would let the plan pass a check that every speaker of the account agrees.
    silent = SpeakerReading(PEER, reachable=False, error="timed out")
    inputs = RepairInputs(
        findings=FINDINGS[:1],
        site=SiteReading(ServiceReading(ServiceStatus.UP, registry=REGISTRY), speakers=(READINGS[0], silent)),
        watch=WATCH,
        repairs=REPAIRS,
        now=NOW,
    )
    choice = choose_repair(inputs, policy=LIVE, alerts=ALERTS, ending_width=4)
    assert _first_refusal(choice) is RefusalReason.ACCOUNT_NOT_READ


def _choose_over(*readings: SpeakerReading) -> RepairChoice:
    inputs = RepairInputs(
        findings=FINDINGS[:1],
        site=SiteReading(ServiceReading(ServiceStatus.UP, registry=REGISTRY), speakers=readings),
        watch=WATCH,
        repairs=REPAIRS,
        now=NOW,
    )
    return choose_repair(inputs, policy=LIVE, alerts=ALERTS, ending_width=4)


def test_a_speaker_this_pass_did_not_read_refuses_not_answering() -> None:
    # The finding is the previous reading's; with no reading of the target there is nothing to
    # plan from, whatever the account's view holds.
    assert _first_refusal(_choose_over(READINGS[1])) is RefusalReason.NOT_ANSWERING


def test_a_target_whose_copy_was_not_read_refuses_account_not_read() -> None:
    # No copy read shows no button missing, so no slot is too young: planning names the unread copy.
    unread = speaker_reading(TARGET, rows=None)
    assert _first_refusal(_choose_over(unread, READINGS[1])) is RefusalReason.ACCOUNT_NOT_READ
