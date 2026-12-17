"""Planning a ``short`` store (design 4.2 to 4.5, 5.1), and choosing it in the account step.

``plan_short`` is driven with every OTHER check satisfied, so the one check under test is what
refuses. Two shapes: cause (a), the speaker lacks button 3 while its own copy holds it; and a loss
on both sides, button 3 gone from the speaker and its copy, restored from the peers. The chooser
tests drive ``choose_repair`` the way a pass does.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    NOW,
    PEER,
    SERVICE,
    SIX,
    STREAMS,
    TARGET,
    account_view,
    orion_preset,
    orion_row,
    orion_rows,
    speaker_reading,
)
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairPolicy,
    AccountRepairRecord,
    AccountRepairs,
)
from soundtouch_watchdog.domain.account_view import RepairInputs, observe_accounts, short_slots
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.locations import ORION_BASE_PATH, orion_location
from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope
from soundtouch_watchdog.domain.presence import Presence, SlotHeld
from soundtouch_watchdog.domain.readings import (
    BmxService,
    DeviceRef,
    RowVerdict,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerReading,
)
from soundtouch_watchdog.domain.repair import RepairEvidence, RepairPlan
from soundtouch_watchdog.domain.repair_choice import RepairChoice, choose_repair
from soundtouch_watchdog.domain.repair_types import (
    Refusal,
    RefusalReason,
    RepairAction,
    RepairPlanSettings,
    RepairResult,
    RepairWrite,
    ServiceOrigin,
)
from soundtouch_watchdog.domain.short_repair import plan_short
from soundtouch_watchdog.domain.watch import AlertKey, Baseline, KeyState, WatchState

ORIGIN = ServiceOrigin.of_url(SERVICE)
assert ORIGIN is not None
BOTH = frozenset({FindingKind.ACCOUNT_SHORT, FindingKind.SHORT})
SETTINGS = RepairPlanSettings(speaker_service=ORIGIN, kinds=BOTH)
REGISTRY = (BmxService("LOCAL_INTERNET_RADIO", f"{SERVICE}{ORION_BASE_PATH}"),)
THIRD = DeviceRef(ip="192.0.2.13", device_id="F0F000000003", name="Speaker 3")
WITHOUT_3 = tuple(p for p in SIX if p.slot != 3)
FULL = orion_rows()
HELD_AT = NOW - 600
FINDING = Finding(FindingKind.SHORT, TARGET.device_id, TARGET.name, "button(s) 3", accept_may_fix=True)
#: The target held button 3 on the pass before the loss with its peers' set, peers answering since.
PRESENT = {
    TARGET.device_id: Presence({slot: SlotHeld(HELD_AT, True) for slot in range(1, 7)}, NOW - 7200),
    PEER.device_id: Presence({slot: SlotHeld(NOW, True) for slot in range(1, 7)}, NOW - 7200),
    THIRD.device_id: Presence({slot: SlotHeld(NOW, True) for slot in range(1, 7)}, NOW - 7200),
}
OWN_COPY = speaker_reading(TARGET, presets=WITHOUT_3, rows=FULL)
BOTH_SIDES = speaker_reading(TARGET, presets=WITHOUT_3, rows=orion_rows(3))
BASELINE = Baseline(device=TARGET, account=ACCOUNT, presets=SIX, taken_at=NOW - 6 * 7 * 86400)


def _evidence(
    target: SpeakerReading,
    *peers: SpeakerReading,
    presence: dict[str, Presence] | None = None,
    registry: tuple[BmxService, ...] | None = REGISTRY,
) -> RepairEvidence:
    readings = (target, *peers)
    return RepairEvidence(
        account_devices=tuple(r.device for r in readings),
        account_readings={r.device.device_id: r for r in readings},
        quiet_view=account_view(at=NOW - 600, slot_since={}),
        registry=registry,
        presence=PRESENT if presence is None else presence,
    )


def _plan(
    target: SpeakerReading = BOTH_SIDES,
    *peers: SpeakerReading,
    presence: dict[str, Presence] | None = None,
    registry: tuple[BmxService, ...] | None = REGISTRY,
    settings: RepairPlanSettings = SETTINGS,
) -> RepairPlan | Refusal:
    chosen = peers or (speaker_reading(PEER, rows=FULL),)
    evidence = _evidence(target, *chosen, presence=presence, registry=registry)
    return plan_short(FINDING, target, BASELINE, evidence=evidence, settings=settings)


def _refused(planned: RepairPlan | Refusal) -> RefusalReason:
    assert isinstance(planned, Refusal), planned
    assert planned.kind is FindingKind.SHORT
    return planned.reason


# --- the two shapes --------------------------------------------------------------------------------


def test_a_button_the_own_copy_still_holds_is_stored_from_that_copy() -> None:
    planned = _plan(OWN_COPY)
    assert isinstance(planned, RepairPlan)
    row = FULL[2]
    assert planned.writes == (RepairWrite(RepairAction.STORE, TARGET, 3, row.location, row.name),)
    assert (planned.kind, planned.from_peers, planned.account) == (FindingKind.SHORT, (), ACCOUNT)


def test_the_own_copy_s_bytes_are_written_however_the_peers_spell_the_station() -> None:
    # The copy holds the absolute form, every peer the relative one: one station, the copy's bytes.
    absolute = orion_location(STREAMS[2], "Station 3", service=SERVICE)
    rows = tuple(replace(row, location=absolute) if row.slot == 3 else row for row in FULL)
    planned = _plan(replace(OWN_COPY, stored_rows=rows), speaker_reading(PEER, rows=FULL))
    assert isinstance(planned, RepairPlan)
    assert [w.location for w in planned.writes] == [absolute]


def test_a_button_lost_on_both_sides_is_restored_from_the_peers() -> None:
    peers = (speaker_reading(PEER, rows=FULL), speaker_reading(THIRD, rows=FULL))
    planned = _plan(BOTH_SIDES, *peers)
    assert isinstance(planned, RepairPlan)
    assert planned.writes == (RepairWrite(RepairAction.STORE, TARGET, 3, FULL[2].location, FULL[2].name),)
    assert planned.from_peers == (3,)


def test_a_last_known_good_weeks_old_does_not_stop_a_restore_the_last_held_pass_vouches_for() -> None:
    # The anchor is the last pass the speaker held the button, never when its last-known-good was taken.
    assert BASELINE.taken_at < HELD_AT - 30 * 86400
    assert isinstance(_plan(), RepairPlan)


def test_both_shapes_in_one_plan_name_only_the_peer_buttons_as_restored() -> None:
    target = speaker_reading(TARGET, presets=tuple(p for p in SIX if p.slot not in {3, 5}), rows=orion_rows(3))
    planned = _plan(target)
    assert isinstance(planned, RepairPlan)
    assert ([w.slot for w in planned.writes], planned.from_peers) == ([3, 5], (3,))


# --- each refusal, with every other check satisfied ------------------------------------------------


def test_nothing_short_any_more_refuses_plan_stale() -> None:
    assert _refused(_plan(speaker_reading(TARGET, rows=FULL))) is RefusalReason.PLAN_STALE


def test_short_not_listed_refuses_kind_not_enabled() -> None:
    settings = replace(SETTINGS, kinds=frozenset({FindingKind.ACCOUNT_SHORT}))
    assert _refused(_plan(settings=settings)) is RefusalReason.KIND_NOT_ENABLED


@pytest.mark.parametrize(
    "peer",
    [
        pytest.param(speaker_reading(PEER, rows=None), id="peer-copy-unread"),
        pytest.param(SpeakerReading(device=PEER, reachable=False), id="peer-unanswered"),
        pytest.param(replace(speaker_reading(PEER, rows=FULL), wedged=True), id="peer-wedged"),
    ],
)
def test_a_peer_not_read_well_enough_to_judge_refuses_account_not_read(peer: SpeakerReading) -> None:
    assert _refused(_plan(BOTH_SIDES, peer)) is RefusalReason.ACCOUNT_NOT_READ


def test_the_target_s_copy_unread_refuses_account_not_read() -> None:
    assert _refused(_plan(replace(BOTH_SIDES, stored_rows=None))) is RefusalReason.ACCOUNT_NOT_READ


@pytest.mark.parametrize(
    ("target", "peer"),
    [
        pytest.param(BOTH_SIDES, speaker_reading(PEER, rows=orion_rows(5)), id="peer-copy-thin"),
        pytest.param(
            BOTH_SIDES,
            speaker_reading(PEER, rows=(*orion_rows(3), orion_row(3, STREAMS[2], RowVerdict.EMPTY_CONTENT))),
            id="peer-copy-row-not-ok",
        ),
        pytest.param(
            speaker_reading(TARGET, presets=WITHOUT_3, rows=orion_rows(3, 5)),
            speaker_reading(PEER, rows=FULL),
            id="target-account-short",
        ),
    ],
)
def test_any_thin_copy_of_the_account_refuses_copy_thin(target: SpeakerReading, peer: SpeakerReading) -> None:
    planned = _plan(target, peer)
    assert _refused(planned) is RefusalReason.COPY_THIN
    assert isinstance(planned, Refusal)
    assert "the account repair goes first" in planned.detail


def test_two_ok_rows_at_the_button_in_the_own_copy_refuse_both_kinds() -> None:
    doubled = (*FULL, replace(FULL[2], index=9, name="Station 3 again"))
    assert _refused(_plan(replace(OWN_COPY, stored_rows=doubled))) is RefusalReason.BOTH_KINDS


@pytest.mark.parametrize(
    ("peer", "said"),
    [
        pytest.param(
            speaker_reading(PEER, presets=WITHOUT_3, rows=orion_rows(3)),
            f"the copy read through it does not hold the station: {PEER.name} ({PEER.device_id}) button(s) 3",
            id="peer-and-its-copy-lack-it",
        ),
        pytest.param(
            speaker_reading(
                PEER, presets=(*WITHOUT_3, orion_preset(3, STREAMS[0])), rows=(*orion_rows(3), orion_row(3, STREAMS[0]))
            ),
            f"holds another station: {PEER.name} ({PEER.device_id}) button(s) 3",
            id="peer-holds-another-station",
        ),
    ],
)
def test_a_store_from_the_own_copy_a_peer_does_not_agree_with_refuses_account_diverges(
    peer: SpeakerReading, said: str
) -> None:
    planned = _plan(OWN_COPY, peer)
    assert _refused(planned) is RefusalReason.ACCOUNT_DIVERGES
    assert isinstance(planned, Refusal)
    assert planned.detail == said


def test_a_peer_that_lacks_the_button_too_does_not_block_a_store_from_the_own_copy() -> None:
    # Two speakers lost button 3 while every copy holds it: the share of either store restores the
    # other, so each is planned a store from its own copy, and neither refuses the other.
    third = speaker_reading(THIRD, rows=FULL)
    peer = speaker_reading(PEER, presets=WITHOUT_3, rows=FULL)
    for finding, target, other in ((FINDING, OWN_COPY, peer), (_short_of(PEER), peer, OWN_COPY)):
        evidence = _evidence(target, other, third)
        planned = plan_short(finding, target, BASELINE, evidence=evidence, settings=SETTINGS)
        assert isinstance(planned, RepairPlan), planned
        row = FULL[2]
        assert planned.writes == (RepairWrite(RepairAction.STORE, target.device, 3, row.location, row.name),)
        assert planned.from_peers == ()


def _short_of(device: DeviceRef) -> Finding:
    return Finding(FindingKind.SHORT, device.device_id, device.name, "button(s) 3", accept_may_fix=True)


def test_no_other_speaker_to_restore_from_refuses_no_source() -> None:
    evidence = _evidence(BOTH_SIDES)
    evidence = replace(evidence, account_devices=(TARGET,), account_readings={TARGET.device_id: BOTH_SIDES})
    assert _refused(plan_short(FINDING, BOTH_SIDES, BASELINE, evidence=evidence, settings=SETTINGS)) is (
        RefusalReason.NO_SOURCE
    )


@pytest.mark.parametrize(
    "third",
    [
        pytest.param(speaker_reading(THIRD, presets=WITHOUT_3, rows=orion_rows(3)), id="peer-lost-it-too"),
        pytest.param(speaker_reading(THIRD, presets=WITHOUT_3, rows=FULL), id="peer-speaker-lacks-it-copy-holds-it"),
        pytest.param(
            speaker_reading(
                THIRD,
                presets=(*WITHOUT_3, orion_preset(3, STREAMS[0])),
                rows=(*orion_rows(3), orion_row(3, STREAMS[0])),
            ),
            id="peers-canonically-different",
        ),
        pytest.param(
            speaker_reading(
                THIRD,
                presets=(*WITHOUT_3, orion_preset(3, STREAMS[2], service=SERVICE)),
                rows=(
                    *orion_rows(3),
                    replace(FULL[2], location=orion_location(STREAMS[2], "Station 3", service=SERVICE)),
                ),
            ),
            id="peer-copies-byte-different",
        ),
    ],
)
def test_peers_not_holding_one_entry_alike_refuse_account_diverges(third: SpeakerReading) -> None:
    planned = _plan(BOTH_SIDES, speaker_reading(PEER, rows=FULL), third)
    assert _refused(planned) is RefusalReason.ACCOUNT_DIVERGES


def _with(device: DeviceRef, seen: Presence) -> dict[str, Presence]:
    return {**PRESENT, device.device_id: seen}


@pytest.mark.parametrize(
    ("presence", "reason"),
    [
        pytest.param(_with(TARGET, Presence({}, NOW - 7200)), RefusalReason.NO_SOURCE, id="never-seen-held"),
        pytest.param({}, RefusalReason.NO_SOURCE, id="no-presence-at-all"),
        pytest.param(
            _with(TARGET, Presence({3: SlotHeld(HELD_AT, False)}, NOW - 7200)),
            RefusalReason.SET_DIFFERED,
            id="set-differed-on-the-last-held-pass",
        ),
        pytest.param(
            _with(PEER, Presence(PRESENT[PEER.device_id].last_held, None)),
            RefusalReason.PEER_MISSED_PASS,
            id="peer-not-answering-now",
        ),
        pytest.param(
            _with(PEER, Presence(PRESENT[PEER.device_id].last_held, HELD_AT + 1)),
            RefusalReason.PEER_MISSED_PASS,
            id="peer-missed-a-pass-after-it",
        ),
        pytest.param(
            {k: v for k, v in PRESENT.items() if k != PEER.device_id},
            RefusalReason.PEER_MISSED_PASS,
            id="peer-never-watched",
        ),
    ],
)
def test_a_restore_the_presence_does_not_vouch_for_is_refused(
    presence: dict[str, Presence], reason: RefusalReason
) -> None:
    assert _refused(_plan(presence=presence)) is reason


def test_a_clock_stepped_back_never_lets_a_peer_that_missed_a_pass_vouch() -> None:
    # Button 3 last held at H, the peer back one pass after H having missed one, then the host
    # clock corrected back an hour: set back to the clock, both times would read equal.
    missed = _with(PEER, Presence(PRESENT[PEER.device_id].last_held, HELD_AT + 600))
    assert _refused(_plan(presence=missed)) is RefusalReason.PEER_MISSED_PASS
    stepped = AccountRepairs(records={}, views={}, presence=missed).with_future_times_reset(now=HELD_AT - 3600)
    assert _refused(_plan(presence=dict(stepped.presence))) is RefusalReason.NO_SOURCE


def test_a_peer_answering_since_the_very_last_held_pass_vouches() -> None:
    assert isinstance(_plan(presence=_with(PEER, Presence({}, HELD_AT))), RepairPlan)


def test_a_location_the_account_must_not_share_refuses_foreign_location() -> None:
    foreign = orion_location(STREAMS[2], "Station 3", service="http://198.51.100.9:8000")
    rows = tuple(replace(row, location=foreign) if row.slot == 3 else row for row in FULL)
    peer = speaker_reading(PEER, presets=(*WITHOUT_3, replace(SIX[2], location=foreign)), rows=rows)
    assert _refused(_plan(replace(OWN_COPY, stored_rows=rows), peer)) is RefusalReason.FOREIGN_LOCATION


def test_an_unread_registry_refuses_host_mismatch() -> None:
    assert _refused(_plan(registry=None)) is RefusalReason.HOST_MISMATCH


# --- the account view times short slots -----------------------------------------------------------


def test_short_slots_are_the_own_copy_s_and_the_both_sides_buttons() -> None:
    assert short_slots(OWN_COPY, BASELINE) == (3,)
    assert short_slots(BOTH_SIDES, BASELINE) == (3,)
    assert short_slots(BOTH_SIDES, None) == ()
    assert short_slots(replace(OWN_COPY, stored_rows=None), BASELINE) == ()


# --- choosing it in the account step ---------------------------------------------------------------

HOLD_S = 300
ALERTS = AlertPolicy(
    thresholds=dict.fromkeys(FindingKind, 1),
    cooldown_s=3600,
    confirm_hold_s=HOLD_S,
    unreachable_scope=UnreachableScope.SPEAKER,
)
LIVE = AccountRepairPolicy(enabled=True, dry_run=False, window_s=21_600, plan=SETTINGS, ending_chars=4)
PEER_READING = speaker_reading(PEER, rows=FULL)
BASELINES = {d.device_id: Baseline(device=d, account=ACCOUNT, presets=SIX, taken_at=NOW - 3600) for d in (TARGET, PEER)}


def _due(*findings: Finding) -> dict[AlertKey, KeyState]:
    return {AlertKey.of(f): replace(KeyState.first(f, now=NOW - HOLD_S), confirm_at=NOW - 1) for f in findings}


def _inputs(*findings: Finding, readings: tuple[SpeakerReading, ...], repairs: AccountRepairs) -> RepairInputs:
    return RepairInputs(
        findings=findings,
        site=SiteReading(ServiceReading(ServiceStatus.UP, registry=REGISTRY), speakers=readings),
        watch=WatchState(keys=_due(*findings), baselines=BASELINES, last_seen={}),
        repairs=repairs,
        now=NOW,
    )


def _choose(
    *findings: Finding,
    readings: tuple[SpeakerReading, ...] = (BOTH_SIDES, PEER_READING),
    slot_since: dict[str, dict[int, int]] | None = None,
    policy: AccountRepairPolicy = LIVE,
    records: dict[str, AccountRepairRecord] | None = None,
) -> RepairChoice:
    since = {TARGET.device_id: {3: NOW - HOLD_S}} if slot_since is None else slot_since
    view = account_view(at=NOW - 600, slot_since=since)
    repairs = AccountRepairs(records=records or {}, views={ACCOUNT: view}, presence=PRESENT)
    inputs = _inputs(*(findings or (FINDING,)), readings=readings, repairs=repairs)
    return choose_repair(inputs, policy=policy, alerts=ALERTS, ending_width=4)


def test_a_confirmed_short_is_chosen_with_its_presence_as_evidence() -> None:
    choice = _choose()
    assert isinstance(choice.plan, RepairPlan)
    assert (choice.plan.kind, choice.plan.from_peers, choice.refused) == (FindingKind.SHORT, (3,), ())


def test_a_short_is_judged_only_while_short_is_listed() -> None:
    policy = replace(LIVE, plan=replace(SETTINGS, kinds=frozenset({FindingKind.ACCOUNT_SHORT})))
    assert _choose(policy=policy) == RepairChoice(plan=None, refused=())


def test_a_short_slot_younger_than_the_confirm_hold_refuses_the_plan() -> None:
    choice = _choose(slot_since={TARGET.device_id: {3: NOW - HOLD_S + 1}})
    assert [(r.reason, r.kind) for r in choice.refused] == [(RefusalReason.SLOT_NOT_CONFIRMED, FindingKind.SHORT)]


def test_an_account_short_is_planned_before_any_short_and_the_short_waits_one_per_pass() -> None:
    # The peer's copy lost button 5; the target lacks button 3 on the speaker while its copy holds it.
    peer = speaker_reading(PEER, rows=orion_rows(5))
    target = speaker_reading(TARGET, presets=WITHOUT_3, rows=FULL)
    adopt = Finding(FindingKind.ACCOUNT_SHORT, PEER.device_id, PEER.name, "button(s) 5")
    since = {TARGET.device_id: {3: NOW - HOLD_S}, PEER.device_id: {5: NOW - HOLD_S}}
    choice = _choose(FINDING, adopt, readings=(target, peer), slot_since=since)
    assert isinstance(choice.plan, RepairPlan)
    assert (choice.plan.kind, choice.plan.target) == (FindingKind.ACCOUNT_SHORT, PEER)
    assert [(r.subject, r.reason, r.kind) for r in choice.refused] == [
        (TARGET.device_id, RefusalReason.ONE_PER_PASS, FindingKind.SHORT)
    ]


def test_two_speakers_short_of_the_same_button_get_one_store_and_never_refuse_each_other() -> None:
    # Both lost button 3 while every copy holds it: one store this pass (the share may or may not
    # carry it to the other), the other waits one-per-pass instead of a standing account-diverges.
    target = speaker_reading(TARGET, presets=WITHOUT_3, rows=FULL)
    peer = speaker_reading(PEER, presets=WITHOUT_3, rows=FULL)
    since = {TARGET.device_id: {3: NOW - HOLD_S}, PEER.device_id: {3: NOW - HOLD_S}}
    choice = _choose(FINDING, _short_of(PEER), readings=(target, peer), slot_since=since)
    assert isinstance(choice.plan, RepairPlan)
    assert (choice.plan.kind, choice.plan.from_peers, [w.slot for w in choice.plan.writes]) == (
        FindingKind.SHORT,
        (),
        [3],
    )
    assert [(r.reason, r.kind) for r in choice.refused] == [(RefusalReason.ONE_PER_PASS, FindingKind.SHORT)]
    assert {choice.plan.target.device_id, choice.refused[0].subject} == {TARGET.device_id, PEER.device_id}


def _dry_record() -> AccountRepairRecord:
    return AccountRepairRecord(
        at=NOW,
        result=RepairResult.DRY_RUN,
        target=TARGET.device_id,
        writes=(),
        before={},
        after={},
        pending_verify=(),
        detail="",
        reported=True,
    )


@pytest.mark.parametrize(
    ("short_dry_run", "refused"),
    [(True, True), (False, False)],
    ids=["dry-short-held-by-a-dry-run", "live-short-not-held"],
)
def test_the_window_asks_the_short_repair_s_own_dry_run(short_dry_run: bool, refused: bool) -> None:
    # The account repair runs live; only the short repair's own flag decides whether a dry run holds it.
    policy = replace(LIVE, short_dry_run=short_dry_run)
    choice = _choose(policy=policy, records={ACCOUNT: _dry_record()})
    assert ([r.reason for r in choice.refused] == [RefusalReason.IN_WINDOW]) is refused
    assert (choice.plan is None) is refused


def test_a_view_is_kept_for_an_account_with_only_a_short_finding_and_times_its_short_slot() -> None:
    inputs = _inputs(FINDING, readings=(BOTH_SIDES, PEER_READING), repairs=AccountRepairs.empty())
    view = observe_accounts(inputs).views.get(ACCOUNT)
    assert view is not None
    assert view.slot_since(TARGET.device_id) == {3: NOW}
    assert view.slot_since(PEER.device_id) == {}
