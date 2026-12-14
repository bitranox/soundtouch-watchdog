"""What a regular pass does with the account repairs it holds: judge, latch, release, report, prune.

A record's pending speakers are judged by the pass's own readings; a SPREAD or did-not-hold verdict
latches the site from that pass, naming the account by its ending and the speakers by name, and a
verdict reached earlier never latches again after a reset. A repair that may have written holds the
alert of its account's speakers until the first regular pass old enough to judge it releases it. A
record whose repair has ended owes its report until a notifier took it, and a new repair of the
account is refused meanwhile, a live one after a dry run included. A record nothing needs any more
is pruned: reported, its window over, its account without a speaker.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    NOW,
    PEER,
    SIX,
    TARGET,
    orion_preset,
    orion_rows,
    speaker_reading,
)
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairPolicy,
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    RepairLatch,
    WrittenSlot,
    outcome_line,
    repair_alert_key,
)
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.repair_types import RefusalReason, RepairResult, StationKey
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from soundtouch_watchdog.domain.readings import SpeakerReading

MIN_AGE_S = 70
WINDOW_S = 6 * 3600
LIVE = AccountRepairPolicy(enabled=True, dry_run=False, window_s=WINDOW_S, plan=None, ending_chars=4)
DRY = replace(LIVE, dry_run=True)
FINDING = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3 missing")
WRITTEN = WrittenSlot(slot=3, station=StationKey.of_preset(SIX[2]))
OTHER = "https://other.example.com/live"


def _pending(*, holds_alert: bool = False) -> AccountRepairRecord:
    return AccountRepairRecord(
        at=NOW - 600,
        result=RepairResult.NOT_VERIFIED,
        target=TARGET.device_id,
        writes=(WRITTEN,),
        before={TARGET.device_id: SIX, PEER.device_id: SIX},
        after={},
        pending_verify=(TARGET.device_id, PEER.device_id),
        detail="adopted button 3",
        holds_alert=holds_alert,
    )


def _repairs(record: AccountRepairRecord, *, latch: RepairLatch | None = None) -> AccountRepairs:
    return AccountRepairs(records={ACCOUNT: record}, views={}, latch=latch)


def _spread_readings() -> dict[str, SpeakerReading]:
    peer = speaker_reading(PEER, rows=orion_rows())
    lost = tuple(orion_preset(2, OTHER) if p.slot == 2 else p for p in peer.presets)
    return {TARGET.device_id: speaker_reading(TARGET, rows=orion_rows()), PEER.device_id: replace(peer, presets=lost)}


def _judged(repairs: AccountRepairs, readings: dict[str, SpeakerReading], *, now: int = NOW) -> AccountRepairs:
    return repairs.judged(readings, now=now, min_age_s=MIN_AGE_S, ending_chars=4)


# --- judged on a regular pass, latched by its verdict ---------------------------------------------


def test_a_spread_judged_on_a_regular_pass_latches_from_that_pass_naming_the_account_by_its_ending() -> None:
    judged = _judged(_repairs(_pending()), _spread_readings())
    assert judged.records[ACCOUNT].result is RepairResult.SPREAD
    assert judged.latch == RepairLatch(
        since=NOW,
        reason=LatchReason.SPREAD,
        detail=f"account ...{ACCOUNT[-4:]}, preset repair spread: {PEER.name} lost a button it held before the write",
    )
    assert judged.latch is not None
    assert PEER.device_id not in judged.latch.detail


def test_a_copy_without_the_written_button_latches_did_not_hold() -> None:
    lost = orion_rows(3)
    readings = {TARGET.device_id: speaker_reading(TARGET, rows=lost), PEER.device_id: speaker_reading(PEER, rows=lost)}
    judged = _judged(_repairs(_pending()), readings)
    assert judged.latch is not None
    assert judged.latch.reason is LatchReason.DID_NOT_HOLD
    assert TARGET.device_id not in judged.latch.detail
    assert PEER.device_id not in judged.latch.detail


def test_a_repair_that_held_latches_nothing() -> None:
    held = {d.device_id: speaker_reading(d, rows=orion_rows()) for d in (TARGET, PEER)}
    judged = _judged(_repairs(_pending()), held)
    assert (judged.records[ACCOUNT].result, judged.latch) == (RepairResult.HELD, None)


def test_a_latch_already_set_is_kept() -> None:
    first = RepairLatch(since=NOW - 60, reason=LatchReason.INTERRUPTED, detail="interrupted")
    judged = _judged(_repairs(_pending(), latch=first), _spread_readings())
    assert judged.latch == first


def test_a_verdict_reached_earlier_does_not_latch_again_after_a_reset() -> None:
    # A person reset the latch the spread set: the record still says spread, and judging it again
    # changes nothing, so the site stays unlatched.
    spread = _judged(_repairs(_pending()), _spread_readings())
    again = _judged(spread.latch_reset(), _spread_readings(), now=NOW + 600)
    assert again.latch is None


# --- the alert held until a pass can judge ---------------------------------------------------------


def test_a_held_repair_holds_the_account_short_alert_of_every_speaker_of_its_account() -> None:
    holding = _repairs(_pending(holds_alert=True))
    expected = {AlertKey(FindingKind.ACCOUNT_SHORT, d.device_id) for d in (TARGET, PEER)}
    assert holding.held_keys() == expected
    assert {repair_alert_key(d.device_id) for d in (TARGET, PEER)} == expected
    assert _repairs(_pending()).held_keys() == frozenset()


def test_the_first_pass_at_the_minimum_age_releases_the_hold_and_a_younger_one_keeps_it() -> None:
    holding = _repairs(_pending(holds_alert=True))
    at = _pending().at
    young = holding.released(now=at + MIN_AGE_S - 1, min_age_s=MIN_AGE_S)
    assert young == holding
    old_enough = holding.released(now=at + MIN_AGE_S, min_age_s=MIN_AGE_S)
    assert old_enough.held_keys() == frozenset()
    assert old_enough.records[ACCOUNT] == _pending()


def test_a_record_that_wrote_nothing_holds_no_alert() -> None:
    with pytest.raises(ValueError, match="only a repair that may have written holds an alert"):
        replace(_pending(), writes=(), holds_alert=True)


# --- the report owed -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "result",
    [RepairResult.HELD, RepairResult.DID_NOT_HOLD, RepairResult.SPREAD, RepairResult.INTERRUPTED],
    ids=lambda result: result.value,
)
def test_an_ended_repair_refuses_report_owed_until_its_report_is_taken(result: RepairResult) -> None:
    ended = replace(_pending(), result=result, pending_verify=(), at=NOW - 2 * WINDOW_S)
    refusal = _repairs(ended).window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE)
    assert refusal is not None
    assert (refusal.reason, refusal.detail) == (
        RefusalReason.REPORT_OWED,
        f"the {result.value} repair is not reported yet",
    )
    reported = _repairs(replace(ended, reported=True))
    assert reported.window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE) is None


def test_an_ended_repair_inside_its_window_refuses_in_window_before_report_owed() -> None:
    # The clock repair's order: the window first, then the report.
    ended = replace(_pending(), result=RepairResult.HELD, pending_verify=())
    refusal = _repairs(ended).window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.IN_WINDOW


def _dry_run(*, reported: bool) -> AccountRepairRecord:
    return replace(_pending(), result=RepairResult.DRY_RUN, writes=(), pending_verify=(), reported=reported)


def test_a_dry_run_whose_report_is_owed_holds_a_live_repair_until_it_is_reported() -> None:
    # A live repair would replace the record the dry run's report is made from.
    refusal = _repairs(_dry_run(reported=False)).window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE)
    assert refusal is not None
    assert (refusal.reason, refusal.detail) == (RefusalReason.REPORT_OWED, "the dry-run repair is not reported yet")
    assert _repairs(_dry_run(reported=True)).window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE) is None
    dry = _repairs(_dry_run(reported=True)).window_problem(FINDING, ACCOUNT, now=NOW, policy=DRY)
    assert dry is not None
    assert dry.reason is RefusalReason.IN_WINDOW


def test_a_repair_with_speakers_still_pending_owes_no_report_yet() -> None:
    assert not _pending().owes_report
    refusal = _repairs(_pending()).window_problem(FINDING, ACCOUNT, now=NOW, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.IN_WINDOW


# --- records nothing needs any more ---------------------------------------------------------------


def _ended(*, reported: bool, age_s: int) -> AccountRepairRecord:
    return replace(_pending(), result=RepairResult.HELD, pending_verify=(), at=NOW - age_s, reported=reported)


@pytest.mark.parametrize(
    ("reported", "age_s", "accounts", "kept"),
    [
        (True, WINDOW_S, (), False),
        (False, WINDOW_S, (), True),
        (True, WINDOW_S - 1, (), True),
        (True, WINDOW_S, (ACCOUNT,), True),
    ],
    ids=["reported-window-over-no-speaker", "report-owed", "window-open", "a-speaker-left"],
)
def test_a_record_is_pruned_only_once_reported_its_window_over_and_its_account_gone(
    reported: bool, age_s: int, accounts: tuple[str, ...], kept: bool
) -> None:
    repairs = _repairs(_ended(reported=reported, age_s=age_s))
    pruned = repairs.pruned(accounts=accounts, now=NOW, window_s=WINDOW_S)
    assert (ACCOUNT in pruned.records) is kept


# --- what a repair's outcome says ------------------------------------------------------------------

NAMES = {TARGET.device_id: TARGET.name, PEER.device_id: PEER.name}


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (
            replace(_pending(), pending_verify=(PEER.device_id,)),
            f"{PEER.name} is not judged yet: not read with the service's copy since the repair",
        ),
        (
            replace(_pending(), pending_verify=(), after={TARGET.device_id: SIX}),
            f"{PEER.name} not judged within 3600 s of the repair: given up",
        ),
        (
            replace(_pending(), result=RepairResult.SPREAD, pending_verify=(), after={PEER.device_id: ()}),
            f"{PEER.name} lost a button it held before the write",
        ),
        (
            replace(_pending(), result=RepairResult.HELD, pending_verify=()),
            "every speaker of the account holds the written buttons",
        ),
    ],
    ids=["pending", "given-up", "spread", "held"],
)
def test_an_outcome_names_speakers_by_name(record: AccountRepairRecord, expected: str) -> None:
    assert outcome_line(record, NAMES) == expected


def test_an_outcome_names_a_speaker_no_longer_watched_by_its_device_id() -> None:
    record = replace(_pending(), pending_verify=(PEER.device_id,))
    assert outcome_line(record, {}).startswith(f"{PEER.device_id} is not judged yet")
