"""The account repair's memory for M3: one window per account, the site latch, and the write-ahead record.

Each test drives :class:`AccountRepairs` directly: the window (G6), the latch (G15), a dry run that
never delays a live repair (G23), a record whose speakers are still to verify, which holds its
account until they are judged or the hour they are waited for is over (G20's record half),
an interrupted repair (G17's latch half) and a reset that clears the latch only (G26b's domain half).
A record keeps what a later pass and the report need, and a latch shows an account by its ending.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from soundtouch_watchdog.domain.account_repair import (
    GIVE_UP_AFTER_S,
    AccountRepairPolicy,
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    RepairLatch,
    WrittenSlot,
)
from soundtouch_watchdog.domain.ahead_note import NotedTime
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.readings import DeviceRef, Preset, SpeakerReading
from soundtouch_watchdog.domain.repair import RepairOutcome, RepairPlan
from soundtouch_watchdog.domain.repair_types import (
    AccountView,
    RefusalReason,
    RepairAction,
    RepairResult,
    RepairWrite,
    SpeakerView,
    StationKey,
)

ACCOUNT = "1000001"
OTHER_ACCOUNT = "1000002"
WINDOW_S = 6 * 3600
NOW = 1_790_519_117
TARGET = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
PEER = DeviceRef(ip="192.0.2.12", device_id="F0F000000002", name="Speaker 2")
FINDING = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3 missing in the service's copy")
PRESET = Preset(slot=3, name="Station 3", source="LOCAL_INTERNET_RADIO", location="/station?data=x", stream="s")
WRITE = RepairWrite(RepairAction.ADOPT, TARGET, 3, "/station?data=x", "Station 3")
LIVE = AccountRepairPolicy(enabled=True, dry_run=False, window_s=WINDOW_S, plan=None, ending_chars=4)
DRY = AccountRepairPolicy(enabled=True, dry_run=True, window_s=WINDOW_S, plan=None, ending_chars=4)
PLAN = RepairPlan(
    account=ACCOUNT,
    kind=FindingKind.ACCOUNT_SHORT,
    target=TARGET,
    writes=(WRITE,),
    planned_from=SpeakerReading(TARGET, reachable=True),
    account_devices=(TARGET, PEER),
    quiet_view=AccountView(NotedTime(NOW - 600), speakers={}),
)


def _outcome(result: RepairResult, *, unverified: tuple[str, ...] = (), at: int = NOW) -> RepairOutcome:
    # Shaped as a repair ends with each result: a dry run sends nothing, and a repair still in
    # progress has read nothing before or after its write.
    read = result is not RepairResult.IN_PROGRESS
    before = {d.device_id: SpeakerReading(d, reachable=True, presets=(PRESET,)) for d in (TARGET, PEER) if read}
    after = {TARGET.device_id: SpeakerReading(TARGET, reachable=True, presets=(PRESET,))} if read else {}
    return RepairOutcome(
        plan=PLAN,
        result=result,
        refusal=None,
        sent=() if result is RepairResult.DRY_RUN else (WRITE,),
        before=before,
        after=after,
        unverified=unverified,
        at=at,
        detail=f"the repair ended {result.value}",
    )


def _record(result: RepairResult, *, at: int) -> AccountRepairRecord:
    # Reported: the window is what these tests judge, not a report still owed.
    return AccountRepairRecord(
        at=at,
        result=result,
        target=TARGET.device_id,
        writes=(),
        before={},
        after={},
        pending_verify=(),
        detail="",
        reported=True,
    )


def _with(result: RepairResult, *, at: int) -> AccountRepairs:
    return AccountRepairs(records={ACCOUNT: _record(result, at=at)}, views={})


# --- the window (G6) and the latch (G15) --------------------------------------------------------


@pytest.mark.parametrize(("age_s", "refused"), [(WINDOW_S - 1, True), (WINDOW_S, False)])
def test_one_repair_per_account_per_window(age_s: int, refused: bool) -> None:
    repairs = _with(RepairResult.HELD, at=NOW - age_s)
    refusal = repairs.window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE)
    assert (refusal is not None and refusal.reason is RefusalReason.IN_WINDOW) is refused


def test_the_window_belongs_to_its_own_account() -> None:
    repairs = _with(RepairResult.HELD, at=NOW - 60)
    assert repairs.window_problem(FINDING, OTHER_ACCOUNT, now=NOW, policy=LIVE) is None


def test_a_latch_refuses_until_reset() -> None:
    latched = AccountRepairs.empty().recorded(_outcome(RepairResult.SPREAD, at=NOW - 2 * WINDOW_S))
    refusal = latched.window_problem(FINDING, OTHER_ACCOUNT, now=NOW, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.LATCHED
    assert latched.latch_reset().window_problem(FINDING, OTHER_ACCOUNT, now=NOW, policy=LIVE) is None


#: Every result that latches, and the reason its latch names (September decision 7).
LATCHES = {
    RepairResult.DID_NOT_HOLD: LatchReason.DID_NOT_HOLD,
    RepairResult.SPREAD: LatchReason.SPREAD,
    RepairResult.INTERRUPTED: LatchReason.INTERRUPTED,
}


@pytest.mark.parametrize("result", list(RepairResult), ids=lambda result: result.value)
def test_exactly_the_latching_results_latch_with_their_own_reason(result: RepairResult) -> None:
    # Every member of RepairResult runs through here, so a result added later is judged too.
    latch = AccountRepairs.empty().recorded(_outcome(result, unverified=(PEER.device_id,))).latch
    reason = LATCHES.get(result)
    expected = (
        None if reason is None else RepairLatch(since=NOW, reason=reason, detail=f"the repair ended {result.value}")
    )
    assert latch == expected


def test_a_refusal_records_nothing() -> None:
    assert AccountRepairs.empty().recorded(_outcome(RepairResult.REFUSED)) == AccountRepairs.empty()


# --- dry runs (G23) -------------------------------------------------------------------------------


def test_a_dry_run_record_does_not_delay_a_live_repair() -> None:
    repairs = _with(RepairResult.DRY_RUN, at=NOW - 60)
    assert repairs.window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE) is None


@pytest.mark.parametrize(("age_s", "refused"), [(WINDOW_S - 1, True), (WINDOW_S, False)])
def test_a_dry_run_repeats_a_plan_once_per_window(age_s: int, refused: bool) -> None:
    repairs = _with(RepairResult.DRY_RUN, at=NOW - age_s)
    refusal = repairs.window_problem(FINDING, ACCOUNT, now=NOW, policy=DRY)
    assert (refusal is not None and refusal.reason is RefusalReason.IN_WINDOW) is refused


# --- speakers still to verify (G20, the record's half) ---------------------------------------------


#: The shortest window the settings allow: no longer than the hour a pending speaker is waited for.
HOUR_WINDOW = replace(LIVE, window_s=GIVE_UP_AFTER_S)


def _pending(*, age_s: int) -> AccountRepairs:
    return AccountRepairs.empty().recorded(
        _outcome(RepairResult.NOT_VERIFIED, unverified=(PEER.device_id,), at=NOW - age_s)
    )


def test_a_not_verified_outcome_keeps_each_unverified_speaker_and_holds_the_account_past_its_window() -> None:
    repairs = _pending(age_s=GIVE_UP_AFTER_S - 1)
    assert repairs.records[ACCOUNT].pending_verify == (PEER.device_id,)
    refusal = repairs.window_problem(FINDING, ACCOUNT, now=NOW, policy=replace(LIVE, window_s=60))
    assert refusal is not None
    assert refusal.reason is RefusalReason.IN_WINDOW
    assert refusal.detail == f"speaker(s) {PEER.device_id} not verified yet"


def _looked(repairs: AccountRepairs, *, at: int) -> AccountRepairs:
    # A regular pass judged the record at ``at`` and left the peer pending.
    return replace(repairs, records={ACCOUNT: replace(repairs.records[ACCOUNT], looked_at=at)})


@pytest.mark.parametrize(("age_s", "refused"), [(GIVE_UP_AFTER_S - 1, True), (GIVE_UP_AFTER_S, False)])
def test_a_speaker_pending_an_hour_after_a_looked_at_repair_no_longer_holds_the_account(
    age_s: int, refused: bool
) -> None:
    # Given up whether or not a pass has given the speaker up since: the window alone decides.
    repairs = _looked(_pending(age_s=age_s), at=NOW - age_s + 600)
    refusal = repairs.window_problem(FINDING, ACCOUNT, now=NOW, policy=HOUR_WINDOW)
    assert (refusal is not None) is refused


@pytest.mark.parametrize("age_s", [GIVE_UP_AFTER_S, 86_400])
def test_a_repair_no_pass_has_looked_at_holds_its_account_past_the_hour(age_s: int) -> None:
    # The next regular pass judges it however late it comes, so the account waits for that pass.
    refusal = _pending(age_s=age_s).window_problem(FINDING, ACCOUNT, now=NOW, policy=HOUR_WINDOW)
    assert refusal is not None
    assert refusal.detail == f"speaker(s) {PEER.device_id} not verified yet"


def test_a_given_up_repair_still_holds_its_account_for_the_window() -> None:
    repairs = _looked(_pending(age_s=GIVE_UP_AFTER_S), at=NOW - GIVE_UP_AFTER_S + 600)
    refusal = repairs.window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE)
    assert refusal is not None
    assert refusal.detail == f"the not-verified repair was {GIVE_UP_AFTER_S} s ago"


@pytest.mark.parametrize("result", [RepairResult.HELD, RepairResult.DID_NOT_HOLD, RepairResult.SPREAD])
def test_only_a_not_verified_outcome_leaves_speakers_to_verify(result: RepairResult) -> None:
    record = AccountRepairs.empty().recorded(_outcome(result, unverified=(PEER.device_id,))).records[ACCOUNT]
    assert record.pending_verify == ()


# --- what the record keeps for the next pass and the report (G20, D7) --------------------------------


def test_a_record_keeps_the_target_the_slots_written_and_every_speaker_before_and_after() -> None:
    # A later pass judges a pending speaker by the adopted slot and stream against its before; the
    # report a crash left owed is rebuilt from the record alone.
    outcome = _outcome(RepairResult.NOT_VERIFIED, unverified=(PEER.device_id,))
    assert AccountRepairs.empty().recorded(outcome).records[ACCOUNT] == AccountRepairRecord(
        at=NOW,
        result=RepairResult.NOT_VERIFIED,
        target=TARGET.device_id,
        writes=(WrittenSlot(slot=3, station=StationKey(compares_as="/station?data=x", name="Station 3")),),
        before={TARGET.device_id: (PRESET,), PEER.device_id: (PRESET,)},
        after={TARGET.device_id: (PRESET,)},
        pending_verify=(PEER.device_id,),
        detail="the repair ended not-verified",
        holds_alert=True,
    )


def test_the_write_ahead_record_names_the_slots_it_set_out_to_write() -> None:
    record = AccountRepairs.empty().begun(PLAN, at=NOW - 60).records[ACCOUNT]
    assert (record.result, record.target, record.writes) == (
        RepairResult.IN_PROGRESS,
        TARGET.device_id,
        (WrittenSlot(slot=3, station=StationKey(compares_as="/station?data=x", name="Station 3")),),
    )


# --- the write-ahead record, interrupted (G17's latch half) -----------------------------------------


def test_an_interrupted_repair_keeps_its_window_and_latches() -> None:
    begun = AccountRepairs.empty().begun(PLAN, at=NOW - 60)
    assert begun.records[ACCOUNT].result is RepairResult.IN_PROGRESS
    loaded = begun.interrupted(now=NOW, ending_chars=4)
    assert loaded.records[ACCOUNT] == replace(begun.records[ACCOUNT], result=RepairResult.INTERRUPTED)
    assert loaded.latch is not None
    assert loaded.latch.reason is LatchReason.INTERRUPTED
    assert loaded.latch.since == NOW


def test_an_interrupted_latch_names_each_account_by_its_ending_only() -> None:
    # The latch goes into every digest, and a digest may go to a public topic.
    second = replace(PLAN, account=OTHER_ACCOUNT)
    begun = AccountRepairs.empty().begun(PLAN, at=NOW - 60).begun(second, at=NOW - 60)
    latch = begun.interrupted(now=NOW, ending_chars=4).latch
    assert latch is not None
    assert latch.detail == "the repair of account(s) ...0001, ...0002 was interrupted"


def test_nothing_in_progress_changes_nothing() -> None:
    repairs = _with(RepairResult.HELD, at=NOW - 60)
    assert repairs.interrupted(now=NOW, ending_chars=4) == repairs


def test_a_latch_already_set_names_the_first_thing_that_went_wrong() -> None:
    spread = AccountRepairs.empty().recorded(_outcome(RepairResult.SPREAD, at=NOW - 600))
    later = spread.begun(PLAN, at=NOW - 60).interrupted(now=NOW, ending_chars=4)
    assert later.latch == spread.latch


# --- reset (G26b, the domain half) and a replaced state (G22, the domain half) -------------------


def test_a_reset_clears_the_latch_and_keeps_every_record() -> None:
    interrupted = AccountRepairs.empty().begun(PLAN, at=NOW - 60).interrupted(now=NOW, ending_chars=4)
    reset = interrupted.latch_reset()
    assert reset.latch is None
    assert reset.records == interrupted.records
    # Its report taken, the interrupted repair's window still holds the account.
    reported = replace(reset, records={ACCOUNT: replace(reset.records[ACCOUNT], reported=True)})
    refusal = reported.window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.IN_WINDOW


def test_a_replaced_state_starts_latched() -> None:
    replaced = AccountRepairs.replaced(at=NOW)
    assert replaced.latch == RepairLatch(
        since=NOW, reason=LatchReason.STATE_REPLACED, detail="the state file had to be replaced"
    )
    assert replaced.records == {}


# --- what a record never holds (its own invariants) ---------------------------------------------


@pytest.mark.parametrize(
    ("pending", "refused"),
    [
        pytest.param((PEER.device_id, PEER.device_id), "pending twice", id="pending-twice"),
        pytest.param(("F0F000000009",), "no presets from before", id="pending-without-before"),
    ],
)
def test_a_record_refuses_a_pending_speaker_it_could_not_judge_later(pending: tuple[str, ...], refused: str) -> None:
    with pytest.raises(ValueError, match=refused):
        AccountRepairRecord(
            at=NOW,
            result=RepairResult.NOT_VERIFIED,
            target=TARGET.device_id,
            writes=(),
            before={TARGET.device_id: (PRESET,), PEER.device_id: (PRESET,)},
            after={},
            pending_verify=pending,
            detail="",
        )


def test_a_record_keeps_each_pending_speaker_with_a_before() -> None:
    # The control: the same record, each pending speaker named once and read before the write.
    record = AccountRepairRecord(
        at=NOW,
        result=RepairResult.NOT_VERIFIED,
        target=TARGET.device_id,
        writes=(),
        before={TARGET.device_id: (PRESET,), PEER.device_id: (PRESET,)},
        after={},
        pending_verify=(PEER.device_id, TARGET.device_id),
        detail="",
    )
    assert record.pending_verify == (TARGET.device_id, PEER.device_id)


_WROTE = WrittenSlot(slot=3, station=StationKey(compares_as="s", name="Station 3"))


@pytest.mark.parametrize(
    ("result", "shape", "refused"),
    [
        pytest.param(
            RepairResult.HELD,
            {"before": {PEER.device_id: (PRESET,)}, "pending_verify": (PEER.device_id,)},
            "only a not-verified repair leaves speakers to verify",
            id="pending-after-a-held-repair",
        ),
        pytest.param(
            RepairResult.DID_NOT_HOLD,
            {"before": {PEER.device_id: (PRESET,)}, "pending_verify": (PEER.device_id,)},
            "only a not-verified repair leaves speakers to verify",
            id="pending-after-a-repair-that-did-not-hold",
        ),
        pytest.param(RepairResult.DRY_RUN, {"writes": (_WROTE,)}, "a dry run sends nothing", id="writes-on-a-dry-run"),
        pytest.param(
            RepairResult.IN_PROGRESS,
            {"before": {PEER.device_id: (PRESET,)}},
            "a repair in progress has read nothing",
            id="before-while-in-progress",
        ),
        pytest.param(
            RepairResult.IN_PROGRESS,
            {"after": {PEER.device_id: (PRESET,)}},
            "a repair in progress has read nothing",
            id="after-while-in-progress",
        ),
    ],
)
def test_a_record_the_state_file_refuses_cannot_be_built(
    result: RepairResult, shape: dict[str, object], refused: str
) -> None:
    # The state document refuses these shapes as never written; the domain refuses to build them,
    # so a save cannot fail on a record the watchdog made.
    with pytest.raises(ValueError, match=refused):
        replace(_record(result, at=NOW), **shape)


@pytest.mark.parametrize(
    ("result", "shape"),
    [
        pytest.param(
            RepairResult.NOT_VERIFIED,
            {"before": {PEER.device_id: (PRESET,)}, "writes": (_WROTE,), "pending_verify": (PEER.device_id,)},
            id="not-verified-with-a-speaker-pending",
        ),
        pytest.param(RepairResult.DRY_RUN, {"before": {PEER.device_id: (PRESET,)}}, id="dry-run-with-its-re-read"),
        pytest.param(RepairResult.IN_PROGRESS, {"writes": (_WROTE,)}, id="in-progress-with-its-writes"),
    ],
)
def test_a_record_the_watchdog_writes_is_built(result: RepairResult, shape: dict[str, object]) -> None:
    # The controls: each shape the repair records builds.
    assert replace(_record(result, at=NOW), **shape).result is result


# --- a clock that is wrong for a while ------------------------------------------------------------


def test_times_ahead_of_the_clock_are_kept_and_counted_from_now() -> None:
    # A host clock that ran ahead and was corrected: a repair's start, a view's time and a slot time
    # in that future would hold the window, the quiet period or the slot for the length of the skew.
    ahead = NOW + 7200
    speakers = {
        TARGET.device_id: SpeakerView(presets=(PRESET,), stored=(), slot_since={3: NotedTime(ahead)}),
        PEER.device_id: SpeakerView(presets=(PRESET,), stored=(), slot_since={3: NotedTime(NOW - 900)}),
    }
    repairs = AccountRepairs(
        records={ACCOUNT: _record(RepairResult.HELD, at=ahead), OTHER_ACCOUNT: _record(RepairResult.HELD, at=NOW - 60)},
        views={
            ACCOUNT: AccountView(NotedTime(ahead), speakers),
            OTHER_ACCOUNT: AccountView(NotedTime(NOW - 60), speakers={}),
        },
    )
    noted = repairs.with_times_ahead_noted(now=NOW)
    assert (noted.records[ACCOUNT].at, noted.records[ACCOUNT].counts_from) == (ahead, NOW)
    assert noted.records[OTHER_ACCOUNT] == repairs.records[OTHER_ACCOUNT]
    assert (noted.views[ACCOUNT].since.own, noted.views[ACCOUNT].quiet_since) == (ahead, NOW)
    assert noted.views[OTHER_ACCOUNT] == repairs.views[OTHER_ACCOUNT]
    assert noted.views[ACCOUNT].slot_since(TARGET.device_id) == {3: NOW}
    assert noted.views[ACCOUNT].slot_since(PEER.device_id) == {3: NOW - 900}
    # A pass notes them again when it observes the account: at the same time, nothing changes.
    assert noted.with_times_ahead_noted(now=NOW) == noted


def _behind(record: AccountRepairRecord, *, first: int, last: int) -> AccountRepairs:
    """The record as two passes saw it whose clocks, ``first`` and ``last``, both read before its time."""
    repairs = AccountRepairs(records={ACCOUNT: record}, views={})
    return repairs.with_times_ahead_noted(now=first).with_times_ahead_noted(now=last)


@pytest.mark.parametrize(
    ("now", "said"),
    [
        (NOW - 3000, "is dated 3000 s after this host's time (its clock was ahead or is behind)"),
        (NOW + 60, "was 60 s ago"),
    ],
    ids=["behind", "right-again"],
)
def test_a_window_refusal_says_when_the_repair_was_by_a_clock_that_was_behind(now: int, said: str) -> None:
    repairs = _behind(_record(RepairResult.HELD, at=NOW), first=NOW - 3600, last=NOW - 3000)
    refusal = repairs.with_times_ahead_noted(now=now).window_problem(FINDING, ACCOUNT, now=now, policy=LIVE)
    assert refusal is not None
    assert refusal.detail == f"the held repair {said}"


@pytest.mark.parametrize(("after_s", "refused"), [(WINDOW_S - 1, True), (WINDOW_S, False)])
def test_a_repair_dated_ahead_holds_its_account_for_one_window_from_the_first_look(after_s: int, refused: bool) -> None:
    # Ahead by ten windows: its own time never comes round while the hold lasts.
    seen_at = NOW - 10 * WINDOW_S
    repairs = _behind(_record(RepairResult.HELD, at=NOW), first=seen_at, last=seen_at + after_s)
    refusal = repairs.window_problem(FINDING, ACCOUNT, now=seen_at + after_s, policy=LIVE)
    assert (refusal is not None) is refused


@pytest.mark.parametrize(("after_s", "kept"), [(WINDOW_S - 1, True), (WINDOW_S, False)])
def test_a_repair_dated_ahead_of_an_account_gone_is_dropped_with_its_hold(after_s: int, kept: bool) -> None:
    seen_at = NOW - 10 * WINDOW_S
    repairs = _behind(_record(RepairResult.HELD, at=NOW), first=seen_at, last=seen_at + after_s)
    pruned = repairs.pruned(accounts=frozenset(), now=seen_at + after_s, window_s=WINDOW_S)
    assert (ACCOUNT in pruned.records) is kept


@pytest.mark.parametrize(("after_s", "pending"), [(GIVE_UP_AFTER_S - 1, True), (GIVE_UP_AFTER_S, False)])
def test_a_repair_dated_ahead_waits_an_hour_for_its_speakers_from_the_first_look(after_s: int, pending: bool) -> None:
    seen_at = NOW - 10 * WINDOW_S
    record = replace(
        _record(RepairResult.NOT_VERIFIED, at=NOW),
        before={PEER.device_id: (PRESET,)},
        pending_verify=(PEER.device_id,),
        looked_at=NOW + 600,
    )
    repairs = _behind(record, first=seen_at, last=seen_at + after_s)
    assert repairs.records[ACCOUNT].awaits_verify(now=seen_at + after_s) is pending


@pytest.mark.parametrize(("now", "noted"), [(NOW + WINDOW_S - 1, True), (NOW + WINDOW_S, False)])
def test_a_note_goes_once_the_repair_s_own_time_is_a_window_old(now: int, noted: bool) -> None:
    # A build before the note was kept refuses a file holding one, so it goes as soon as it may.
    owed = replace(_record(RepairResult.HELD, at=NOW), reported=False)
    repairs = _behind(owed, first=NOW - 3600, last=NOW - 3000)
    kept = repairs.pruned(accounts=frozenset({ACCOUNT}), now=now, window_s=WINDOW_S).records[ACCOUNT]
    assert (kept.ahead is not None) is noted
    assert replace(kept, ahead=None) == owed
