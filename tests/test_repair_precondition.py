"""The re-read before an account repair writes, and how a later regular pass judges what it wrote.

``precondition`` runs the checks in their fixed order on the fresh re-read of every speaker of the
account, each with its own reason: the target answered (G16), every speaker answered with its
copy read, every speaker's radio source READY and none wedged, the target named first (G2), the
target and the copy still as planned (G1, G9), every speaker holding the station the write adopts
(G19b), and the account quiet (G18b).
``judge_repair`` judges a ``not-verified`` record's pending speakers from a regular pass's
readings once the record is old enough for the player's cache to show the write: a speaker that
lost what it held is SPREAD (G8), from its presets alone when the service's copy could not be
read, a copy without the written row did not hold (G4b), and a copy that could not be read leaves
a speaker that lost nothing pending (G4c). SPREAD and did-not-hold are final: the speakers still
pending then are judged no more, so the judged record is one the state file takes. Every regular
pass at least the minimum age after the repair looks at it; a speaker still pending once the
repair is ``GIVE_UP_AFTER_S`` old AND an earlier pass has looked is given up: the repair ends
``not-verified`` with nothing pending, and an answer after that is never judged. The first look
judges as usual however late it comes (a long pass interval, a watchdog that was down, a clock
that stepped forward), so no repair goes unchecked.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import (
    NOW,
    PEER,
    SIX,
    STREAMS,
    TARGET,
    account_plan,
    adopt_write,
    orion_preset,
    orion_row,
    orion_rows,
    speaker_reading,
)
from soundtouch_watchdog.adapters.state.document import StateDocument, document_of, state_of
from soundtouch_watchdog.application.state import StoredState
from soundtouch_watchdog.domain.account_repair import (
    GIVE_UP_AFTER_S,
    AccountRepairRecord,
    AccountRepairs,
    WrittenSlot,
    judge_repair,
    precondition,
    read_whole,
)
from soundtouch_watchdog.domain.readings import RowVerdict, SpeakerInfo, SpeakerReading, StoredRow
from soundtouch_watchdog.domain.repair_types import RefusalReason, RepairResult, StationKey

QUIET_S = 180
OTHER = "https://other.example.com/live"


def _fresh(**changed: SpeakerReading | None) -> dict[str, SpeakerReading]:
    readings = {"target": speaker_reading(TARGET), "peer": speaker_reading(PEER), **changed}
    ids = {"target": TARGET.device_id, "peer": PEER.device_id}
    return {ids[who]: reading for who, reading in readings.items() if reading is not None}


def _with_slot(reading: SpeakerReading, slot: int, stream: str) -> SpeakerReading:
    presets = tuple(orion_preset(slot, stream) if p.slot == slot else p for p in reading.presets)
    return replace(reading, presets=presets)


def _refused(fresh: dict[str, SpeakerReading], *, quiet_since: int = NOW - 600) -> RefusalReason | None:
    refusal = precondition(account_plan(quiet_since=quiet_since), fresh, now=NOW, quiet_s=QUIET_S)
    return None if refusal is None else refusal.reason


@pytest.mark.parametrize(("after_s", "refused"), [(QUIET_S - 1, True), (QUIET_S, False)])
def test_a_view_dated_ahead_is_quiet_one_period_after_the_pass_that_saw_it_so(after_s: int, refused: bool) -> None:
    # The re-read's clock is later than the pass's, which noted the view's time as ahead.
    plan = account_plan(quiet_since=NOW + 7200)
    plan = replace(plan, quiet_view=plan.quiet_view.noted(now=NOW))
    assert (precondition(plan, _fresh(), now=NOW + after_s, quiet_s=QUIET_S) is not None) is refused


def test_a_clock_set_right_between_the_pass_and_the_re_read_ends_no_quiet_period() -> None:
    # The pass read a clock two hours behind; the re-read, a minute later, the right one.
    plan = account_plan(quiet_since=NOW)
    plan = replace(plan, quiet_view=plan.quiet_view.noted(now=NOW - 7200))
    refusal = precondition(plan, _fresh(), now=NOW + 60, quiet_s=QUIET_S)
    assert refusal is not None
    assert refusal.reason is RefusalReason.NOT_QUIET


def test_an_account_as_planned_and_quiet_passes() -> None:
    assert _refused(_fresh()) is None


@pytest.mark.parametrize(
    "target",
    [None, replace(speaker_reading(TARGET), reachable=False, info=None)],
    ids=["not-re-read", "unreachable"],
)
def test_never_touches_a_speaker_that_did_not_answer(target: SpeakerReading | None) -> None:
    assert _refused(_fresh(target=target)) is RefusalReason.NOT_ANSWERING


@pytest.mark.parametrize(
    "peer",
    [None, replace(speaker_reading(PEER), stored_rows=None)],
    ids=["peer-not-re-read", "peer-copy-not-read"],
)
def test_a_speaker_of_the_account_not_read_whole_refuses(peer: SpeakerReading | None) -> None:
    assert _refused(_fresh(peer=peer)) is RefusalReason.ACCOUNT_NOT_READ


@pytest.mark.parametrize(
    "fresh",
    [
        _fresh(peer=replace(speaker_reading(PEER), radio_ready=False)),
        _fresh(peer=replace(speaker_reading(PEER), wedged=True)),
        _fresh(target=replace(speaker_reading(TARGET), radio_ready=False)),
        _fresh(target=replace(speaker_reading(TARGET), wedged=True)),
    ],
    ids=["peer-radio-not-ready", "peer-wedged", "target-radio-not-ready", "target-wedged"],
)
def test_a_re_read_planning_would_not_judge_does_not_stand_for_the_account(fresh: dict[str, SpeakerReading]) -> None:
    # Planning and the account view take presets only from a judgeable reading; a re-read that
    # answered with its copy but is not READY, or is wedged, would put untrusted presets in the view.
    assert not read_whole(account_plan(), fresh)


def test_a_re_read_judging_every_speaker_stands_for_the_account() -> None:
    assert read_whole(account_plan(), _fresh())


def test_never_writes_while_the_radio_source_is_not_ready() -> None:
    # Presets and copy as planned, so every later check would pass.
    assert _refused(_fresh(target=replace(speaker_reading(TARGET), radio_ready=False))) is RefusalReason.RADIO_NOT_READY


def test_never_writes_while_the_target_is_wedged() -> None:
    assert _refused(_fresh(target=replace(speaker_reading(TARGET), wedged=True))) is RefusalReason.WEDGED


@pytest.mark.parametrize(
    ("peer", "reason"),
    [
        (replace(speaker_reading(PEER), radio_ready=False), RefusalReason.RADIO_NOT_READY),
        (replace(speaker_reading(PEER), wedged=True), RefusalReason.WEDGED),
    ],
    ids=["peer-radio-not-ready", "peer-wedged"],
)
def test_never_writes_while_a_peer_of_the_account_is_not_ready_or_wedged(
    peer: SpeakerReading, reason: RefusalReason
) -> None:
    # Sharing carries the adopt to every speaker of the account, and the peer's presets decide
    # whether every speaker holds the station and become the baseline a later pass judges spread
    # by: planning trusts them only READY and not wedged, so the re-read must too.
    refusal = precondition(account_plan(), _fresh(peer=peer), now=NOW, quiet_s=QUIET_S)
    assert refusal is not None
    assert refusal.reason is reason
    assert PEER.name in refusal.detail


def test_a_target_whose_button_changed_since_planning_is_stale() -> None:
    target = _with_slot(speaker_reading(TARGET), 3, OTHER)
    peer = _with_slot(speaker_reading(PEER), 3, OTHER)
    assert _refused(_fresh(target=target, peer=peer)) is RefusalReason.PLAN_STALE


def test_a_copy_someone_fixed_since_planning_is_stale() -> None:
    whole = orion_rows()
    fresh = _fresh(target=speaker_reading(TARGET, rows=whole), peer=speaker_reading(PEER, rows=whole))
    assert _refused(fresh) is RefusalReason.PLAN_STALE


def test_a_speaker_of_the_account_holding_another_station_refuses() -> None:
    assert _refused(_fresh(peer=_with_slot(speaker_reading(PEER), 3, OTHER))) is RefusalReason.ACCOUNT_DIVERGES


def test_an_account_that_changed_inside_the_quiet_period_refuses() -> None:
    assert _refused(_fresh(), quiet_since=NOW - QUIET_S + 1) is RefusalReason.NOT_QUIET
    assert _refused(_fresh(), quiet_since=NOW - QUIET_S) is None


def test_an_account_that_changed_since_it_was_last_seen_whole_refuses() -> None:
    # Button 5, not the one written: any change to the account means a person may be at work.
    assert _refused(_fresh(peer=_with_slot(speaker_reading(PEER), 5, OTHER))) is RefusalReason.NOT_QUIET


def test_the_checks_run_in_their_order() -> None:
    # Not READY and changed since the view: the earlier check names it.
    target = replace(_with_slot(speaker_reading(TARGET), 5, OTHER), radio_ready=False)
    assert _refused(_fresh(target=target)) is RefusalReason.RADIO_NOT_READY
    # A peer not READY that also holds another station: its untrusted presets are never compared.
    peer = replace(_with_slot(speaker_reading(PEER), 3, OTHER), radio_ready=False)
    assert _refused(_fresh(peer=peer)) is RefusalReason.RADIO_NOT_READY


def test_the_target_is_named_before_a_peer() -> None:
    target = replace(speaker_reading(TARGET), radio_ready=False)
    peer = replace(speaker_reading(PEER), wedged=True)
    refusal = precondition(account_plan(), _fresh(target=target, peer=peer), now=NOW, quiet_s=QUIET_S)
    assert refusal is not None
    assert (refusal.reason, refusal.detail) == (
        RefusalReason.RADIO_NOT_READY,
        f"{TARGET.name}'s radio source is not READY",
    )


def test_a_refusal_names_the_target_as_its_subject() -> None:
    refusal = precondition(account_plan(), _fresh(target=None), now=NOW, quiet_s=QUIET_S)
    assert refusal is not None
    assert refusal.subject == TARGET.device_id


# --- judging a repair the next regular pass reads ----------------------------------------------

WRITTEN = WrittenSlot(slot=3, station=StationKey(compares_as=STREAMS[2], name="Station 3"))
HELD_ROWS = orion_rows()
#: The last verify_after_s: how old a repair must be before a regular pass judges it.
MIN_AGE_S = 70


def _judge(record: AccountRepairRecord, readings: dict[str, SpeakerReading], *, now: int = NOW) -> AccountRepairRecord:
    return judge_repair(record, readings, now=now, min_age_s=MIN_AGE_S)


def _record(*, result: RepairResult = RepairResult.NOT_VERIFIED) -> AccountRepairRecord:
    pending = (TARGET.device_id, PEER.device_id) if result is RepairResult.NOT_VERIFIED else ()
    return AccountRepairRecord(
        at=NOW - 600,
        result=result,
        target=TARGET.device_id,
        writes=() if result is RepairResult.DRY_RUN else (WRITTEN,),
        before={TARGET.device_id: SIX, PEER.device_id: SIX},
        after={},
        pending_verify=pending,
        detail="adopted slot 3",
    )


def _read(*, target: SpeakerReading | None = None, peer: SpeakerReading | None = None) -> dict[str, SpeakerReading]:
    held = {"target": speaker_reading(TARGET, rows=HELD_ROWS), "peer": speaker_reading(PEER, rows=HELD_ROWS)}
    chosen = {"target": target or held["target"], "peer": peer or held["peer"]}
    return {TARGET.device_id: chosen["target"], PEER.device_id: chosen["peer"]}


def test_a_copy_every_speaker_reads_with_the_written_row_held() -> None:
    judged = _judge(_record(), _read())
    assert (judged.result, judged.pending_verify) == (RepairResult.HELD, ())
    assert dict(judged.after) == {TARGET.device_id: SIX, PEER.device_id: SIX}


def test_an_adopt_the_service_does_not_keep_did_not_hold() -> None:
    lost = orion_rows(3)
    judged = _judge(_record(), _read(target=speaker_reading(TARGET, rows=lost), peer=speaker_reading(PEER, rows=lost)))
    assert judged.result is RepairResult.DID_NOT_HOLD
    assert judged.pending_verify == ()


def test_a_written_row_the_service_does_not_judge_ok_did_not_hold() -> None:
    rows = tuple(
        orion_row(r.slot, STREAMS[r.slot - 1], RowVerdict.EMPTY_CONTENT) if r.slot == 3 else r for r in HELD_ROWS
    )
    judged = _judge(_record(), _read(target=speaker_reading(TARGET, rows=rows), peer=speaker_reading(PEER, rows=rows)))
    assert judged.result is RepairResult.DID_NOT_HOLD


def test_an_unreadable_stored_copy_at_verify_is_not_verified() -> None:
    unread = speaker_reading(PEER, rows=None)
    judged = _judge(_record(), _read(peer=unread))
    assert (judged.result, judged.pending_verify) == (RepairResult.NOT_VERIFIED, (PEER.device_id,))
    assert dict(judged.after) == {TARGET.device_id: SIX}


def test_a_lost_button_spreads_though_the_service_s_copy_is_unread() -> None:
    # The service is down after the adopt, the peer answers READY and visibly lost button 2: its
    # presets alone show the spread, so the repair latches now rather than waiting for the copy.
    peer = _with_slot(speaker_reading(PEER, rows=None), 2, OTHER)
    judged = _judge(_record(), _read(peer=peer))
    assert (judged.result, judged.pending_verify) == (RepairResult.SPREAD, ())
    assert judged.detail == f"{PEER.device_id} no longer holds what it held before the write"
    assert dict(judged.after) == {TARGET.device_id: SIX, PEER.device_id: peer.presets}


def test_without_any_copy_read_a_repair_never_reads_as_did_not_hold() -> None:
    # Whether the written button held is a question about the service's copy alone: with no copy
    # read, nothing lost on the speakers leaves every one of them pending.
    unread = _read(target=speaker_reading(TARGET, rows=None), peer=speaker_reading(PEER, rows=None))
    judged = _judge(_record(), unread)
    assert (judged.result, judged.pending_verify) == (
        RepairResult.NOT_VERIFIED,
        tuple(sorted((TARGET.device_id, PEER.device_id))),
    )
    assert dict(judged.after) == {}


_UNREAD_AND_LOST = _with_slot(speaker_reading(PEER, rows=None), 2, OTHER)


@pytest.mark.parametrize(
    "peer",
    [
        replace(_UNREAD_AND_LOST, wedged=True),
        replace(_UNREAD_AND_LOST, radio_ready=False),
        replace(
            _UNREAD_AND_LOST,
            info=SpeakerInfo(device_id="F0F0000000FF", name="Other", account="1000001", marge_url=""),
        ),
    ],
    ids=["wedged", "radio-not-ready", "another-speaker-answers"],
)
def test_presets_planning_would_not_trust_judge_nothing_without_the_copy(peer: SpeakerReading) -> None:
    judged = _judge(_record(), _read(peer=peer))
    assert (judged.result, judged.pending_verify) == (RepairResult.NOT_VERIFIED, (PEER.device_id,))


def test_a_speaker_the_pass_did_not_read_stays_pending() -> None:
    readings = {TARGET.device_id: speaker_reading(TARGET, rows=HELD_ROWS)}
    judged = _judge(_record(), readings)
    assert (judged.result, judged.pending_verify) == (RepairResult.NOT_VERIFIED, (PEER.device_id,))


def test_a_write_that_changes_another_speaker_latches() -> None:
    changed = _with_slot(speaker_reading(PEER, rows=HELD_ROWS), 2, OTHER)
    judged = _judge(_record(), _read(peer=changed))
    assert judged.result is RepairResult.SPREAD
    assert PEER.device_id in judged.detail


def test_spread_outranks_a_copy_that_did_not_hold() -> None:
    lost = orion_rows(3)
    changed = _with_slot(speaker_reading(PEER, rows=lost), 2, OTHER)
    judged = _judge(_record(), _read(target=speaker_reading(TARGET, rows=lost), peer=changed))
    assert judged.result is RepairResult.SPREAD


@pytest.mark.parametrize("result", [RepairResult.HELD, RepairResult.DID_NOT_HOLD, RepairResult.DRY_RUN])
def test_a_record_with_nothing_pending_is_left_as_it_is(result: RepairResult) -> None:
    record = _record(result=result)
    assert _judge(record, _read()) is record


def test_a_repair_younger_than_the_cache_lag_is_not_judged_yet() -> None:
    # A regular pass soon after the repair reads the player's stale copy without button 3: judged
    # now, a repair that will hold would read as did-not-hold and latch the site.
    lost = orion_rows(3)
    stale = _read(target=speaker_reading(TARGET, rows=lost), peer=speaker_reading(PEER, rows=lost))
    record = replace(_record(), at=NOW - 30)
    assert _judge(record, stale) is record
    old_enough = replace(_record(), at=NOW - MIN_AGE_S)
    assert _judge(old_enough, stale).result is RepairResult.DID_NOT_HOLD


# --- giving up on a speaker not judged in time ---------------------------------------------------


def _edited_own_button_1() -> SpeakerReading:
    # A person reprogrammed button 1 of the peer, a preset edit that has nothing to do with the repair.
    return _with_slot(speaker_reading(PEER, rows=HELD_ROWS), 1, OTHER)


TARGET_ONLY = {TARGET.device_id: speaker_reading(TARGET, rows=HELD_ROWS)}


def test_a_speaker_that_answers_only_days_later_is_given_up_and_never_judged() -> None:
    # The peer is unplugged at the next pass, which judges the target alone; it comes back nine
    # days later with button 1 edited by its owner.
    record = replace(_record(), at=NOW)
    next_pass = _judge(record, TARGET_ONLY, now=NOW + 600)
    assert (next_pass.result, next_pass.pending_verify) == (RepairResult.NOT_VERIFIED, (PEER.device_id,))
    given_up = _judge(next_pass, {}, now=NOW + GIVE_UP_AFTER_S)
    assert (given_up.result, given_up.pending_verify) == (RepairResult.NOT_VERIFIED, ())
    assert given_up.detail == f"{PEER.device_id} not judged within {GIVE_UP_AFTER_S} s of the repair: given up"
    assert dict(given_up.after) == {TARGET.device_id: SIX}
    assert _saved_and_loaded(given_up) == given_up
    late = _judge(given_up, _read(peer=_edited_own_button_1()), now=NOW + 9 * 86_400)
    assert late is given_up


def test_the_first_pass_after_a_long_pass_interval_judges_and_a_lost_button_latches() -> None:
    # site_pass_s may be up to a day, so the first regular pass after the repair comes long after
    # the hour. It is the first look at the repair and judges it as any pass would.
    record = replace(_record(), at=NOW)
    judged = _judge(record, _read(peer=_edited_own_button_1()), now=NOW + 86_400)
    assert (judged.result, judged.pending_verify) == (RepairResult.SPREAD, ())


def test_the_first_pass_after_the_watchdog_was_down_judges_the_repair() -> None:
    # The host rebooted right after the repair and the watchdog came back two hours later (a clock
    # stepped forward by as much reads the same): the copy lacks the written button.
    record = replace(_record(), at=NOW)
    lost = orion_rows(3)
    readings = _read(target=speaker_reading(TARGET, rows=lost), peer=speaker_reading(PEER, rows=lost))
    judged = _judge(record, readings, now=NOW + 2 * GIVE_UP_AFTER_S)
    assert (judged.result, judged.pending_verify) == (RepairResult.DID_NOT_HOLD, ())


def test_a_speaker_that_stays_off_is_given_up_after_the_hour_once_a_pass_has_looked() -> None:
    record = replace(_record(), at=NOW)
    looked = _judge(record, TARGET_ONLY, now=NOW + 2 * GIVE_UP_AFTER_S)
    assert (looked.result, looked.pending_verify) == (RepairResult.NOT_VERIFIED, (PEER.device_id,))
    assert looked.looked_at == NOW + 2 * GIVE_UP_AFTER_S
    assert _saved_and_loaded(looked) == looked
    given_up = _judge(looked, {}, now=NOW + 2 * GIVE_UP_AFTER_S + 600)
    assert (given_up.result, given_up.pending_verify) == (RepairResult.NOT_VERIFIED, ())
    assert given_up.detail == f"{PEER.device_id} not judged within {GIVE_UP_AFTER_S} s of the repair: given up"


def test_a_pass_younger_than_the_minimum_age_is_no_look() -> None:
    # It cannot judge the write yet, so it does not count as having looked at the repair either.
    record = replace(_record(), at=NOW)
    assert _judge(record, TARGET_ONLY, now=NOW + MIN_AGE_S - 1) is record


def test_a_look_keeps_the_time_of_the_first() -> None:
    record = replace(_record(), at=NOW)
    first = _judge(record, TARGET_ONLY, now=NOW + 600)
    assert _judge(first, TARGET_ONLY, now=NOW + 1200).looked_at == NOW + 600


def test_a_speaker_judged_before_the_hour_keeps_the_rules() -> None:
    record = replace(_record(), at=NOW)
    judged = _judge(record, _read(peer=_edited_own_button_1()), now=NOW + 50 * 60)
    assert judged.result is RepairResult.SPREAD


@pytest.mark.parametrize(
    ("age_s", "result"),
    [(GIVE_UP_AFTER_S - 1, RepairResult.SPREAD), (GIVE_UP_AFTER_S, RepairResult.NOT_VERIFIED)],
    ids=["last-second-judged", "the-hour-given-up"],
)
def test_at_the_default_interval_the_hour_is_the_first_age_given_up(age_s: int, result: RepairResult) -> None:
    # The pass ten minutes after the repair looked and found the peer off; at the 600 s default
    # the passes after it fall inside the hour, so the hour decides as it did before a look counted.
    record = replace(_record(), at=NOW)
    looked = _judge(record, TARGET_ONLY, now=NOW + 600)
    judged = _judge(looked, _read(peer=_edited_own_button_1()), now=NOW + age_s)
    assert (judged.result, judged.pending_verify) == (result, ())


def _saved_and_loaded(record: AccountRepairRecord) -> AccountRepairRecord:
    repairs = AccountRepairs(records={"1000001": record}, views={})
    saved = json.dumps(document_of(replace(StoredState.fresh(), account_repairs=repairs)).saved_form())
    return state_of(StateDocument.model_validate(json.loads(saved))).account_repairs.records["1000001"]


@pytest.mark.parametrize(
    ("target_rows", "peer_change", "result"),
    [
        pytest.param(orion_rows(3), None, RepairResult.DID_NOT_HOLD, id="did-not-hold"),
        pytest.param(HELD_ROWS, (2, OTHER), RepairResult.SPREAD, id="spread"),
    ],
)
def test_a_final_verdict_with_a_speaker_still_unjudged_is_saved_and_loaded(
    target_rows: tuple[StoredRow, ...], peer_change: tuple[int, str] | None, result: RepairResult
) -> None:
    # The peer answers but its radio source is not READY (it plays Bluetooth), so it cannot be
    # judged; the target's reading already decides the repair, which latches on this pass.
    peer = replace(speaker_reading(PEER, rows=HELD_ROWS), radio_ready=False)
    target = speaker_reading(TARGET, rows=target_rows)
    if peer_change is not None:
        target = _with_slot(target, *peer_change)
    try:
        judged = _judge(_record(), _read(target=target, peer=peer))
    except ValueError as refused:
        pytest.fail(f"judging built a record the state file refuses: {refused}")
    assert (judged.result, judged.pending_verify) == (result, ())
    assert dict(judged.after) == {TARGET.device_id: target.presets}
    assert _saved_and_loaded(judged) == judged


def test_a_speaker_still_pending_beside_one_that_held_stays_not_verified_and_is_saved() -> None:
    peer = replace(speaker_reading(PEER, rows=HELD_ROWS), radio_ready=False)
    judged = _judge(_record(), _read(peer=peer))
    assert (judged.result, judged.pending_verify) == (RepairResult.NOT_VERIFIED, (PEER.device_id,))
    assert _saved_and_loaded(judged) == judged


def test_a_repair_that_wrote_nothing_has_nothing_to_judge() -> None:
    # Every adopt provably failed (refused, never sent): nothing was written, nobody is pending.
    record = replace(_record(), writes=(), pending_verify=())
    assert _judge(record, _read(target=_with_slot(speaker_reading(TARGET, rows=HELD_ROWS), 2, OTHER))) is record


def test_a_written_button_is_looked_for_by_the_key_its_location_compares_by() -> None:
    # The record keeps what the adopted location compares by, as the re-read before the write
    # compared it: a write carries no decoded stream of its own that could go stale beside it.
    record = replace(_record(), writes=(WrittenSlot.of(adopt_write(3)),))
    assert record.writes[0].station.compares_as == STREAMS[2]
    assert _judge(record, _read()).result is RepairResult.HELD
