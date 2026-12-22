"""The account repair report (D7): owed once a repair has ended, told once, account-wide sharing named.

Every report names the account by its ending only and says that preset sharing is account-wide (G5);
speakers are named by name, never by device id. A spread report says a person's own change in the
window reads the same and is reset with ``repair-reset`` (the owner's "if you changed it yourself,
reset"); spread and did-not-hold reports say a speaker moved to another account or reset reads the
same. A delivery marks a record by compare and mark, so a newer repair of the account stays owed.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    NOW,
    PEER,
    SIX,
    TARGET,
    account_plan,
    orion_preset,
    orion_rows,
    speaker_reading,
)
from soundtouch_watchdog.adapters.state.document import StateDocument, document_of, state_of
from soundtouch_watchdog.application.state import StoredState
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairPolicy,
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    RepairLatch,
    WrittenSlot,
)
from soundtouch_watchdog.domain.account_report import (
    AccountRepairKey,
    mark_account_reported,
    owed_account_reports,
    repair_notes,
    with_account_reports,
)
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.repair_types import RepairResult, StationKey

if TYPE_CHECKING:
    from soundtouch_watchdog.domain.readings import Preset

WINDOW_S = 6 * 3600
LIVE = AccountRepairPolicy(enabled=True, dry_run=False, window_s=WINDOW_S, plan=None, ending_chars=4)
NAMES = {TARGET.device_id: TARGET.name, PEER.device_id: PEER.name}
WRITTEN = WrittenSlot(slot=3, station=StationKey.of_preset(SIX[2]))
LOST = tuple(orion_preset(2, "https://other.example.com/live") if p.slot == 2 else p for p in SIX)
BOTH = {TARGET.device_id: SIX, PEER.device_id: SIX}


def _ended(
    result: RepairResult,
    *,
    after: dict[str, tuple[Preset, ...]] | None = None,
    before: dict[str, tuple[Preset, ...]] | None = None,
) -> AccountRepairRecord:
    unread = result in {RepairResult.DRY_RUN, RepairResult.IN_PROGRESS}
    return AccountRepairRecord(
        at=NOW - 600,
        result=result,
        target=TARGET.device_id,
        writes=() if result is RepairResult.DRY_RUN else (WRITTEN,),
        before=BOTH if before is None else before,
        after=({} if unread else BOTH) if after is None else after,
        pending_verify=(),
        detail=f"would adopt button 3 into account ...{ACCOUNT[-4:]}'s copy",
    )


def _interrupted(repairs: AccountRepairs | None = None) -> AccountRepairs:
    # As production leaves it: the write-ahead record, which has read no presets yet, turned
    # interrupted by the next load.
    begun = AccountRepairs.empty().begun(account_plan(), at=NOW - 600) if repairs is None else repairs
    return begun.interrupted(now=NOW, ending_chars=4)


#: Every way a repair ends with a report owed, as the record keeps it.
ENDED = {
    "held": _ended(RepairResult.HELD),
    "did-not-hold": _ended(RepairResult.DID_NOT_HOLD),
    "spread": _ended(RepairResult.SPREAD, after={TARGET.device_id: SIX, PEER.device_id: LOST}),
    "interrupted": _interrupted().records[ACCOUNT],
    "dry-run": _ended(RepairResult.DRY_RUN),
    "given-up": _ended(RepairResult.NOT_VERIFIED, after={TARGET.device_id: SIX}),
}


def _text(record: AccountRepairRecord, *, latch: RepairLatch | None = None) -> Message:
    repairs = AccountRepairs(records={ACCOUNT: record}, views={}, latch=latch)
    reports = owed_account_reports(repairs, names=NAMES, window_s=WINDOW_S, ending_chars=4)
    message = with_account_reports(None, reports, site="home", tz=UTC)
    assert message is not None
    return message


@pytest.mark.parametrize("record", list(ENDED.values()), ids=list(ENDED))
def test_every_outcome_names_account_wide_sharing(record: AccountRepairRecord) -> None:
    body = _text(record).body
    assert f"Preset sharing is account-wide: one adopt into account ...{ACCOUNT[-4:]}'s copy reaches" in body
    assert ACCOUNT not in body.replace(f"...{ACCOUNT[-4:]}", "")


def _judged_latch(*, peer_lost: bool) -> RepairLatch:
    # The latch a regular pass sets when it judges a repair: spread, or the copy did not hold.
    pending = replace(_ended(RepairResult.NOT_VERIFIED, after={}), pending_verify=(TARGET.device_id, PEER.device_id))
    peer = speaker_reading(PEER, rows=orion_rows() if peer_lost else orion_rows(3))
    readings = {
        TARGET.device_id: speaker_reading(TARGET, rows=orion_rows() if peer_lost else orion_rows(3)),
        PEER.device_id: replace(peer, presets=LOST) if peer_lost else peer,
    }
    repairs = AccountRepairs(records={ACCOUNT: pending}, views={})
    latch = repairs.judged(readings, now=NOW, min_age_s=70, ending_chars=4).latch
    assert latch is not None
    return latch


def _interrupted_latch() -> RepairLatch:
    running = _ended(RepairResult.IN_PROGRESS, before={}, after={})
    latch = AccountRepairs(records={ACCOUNT: running}, views={}).interrupted(now=NOW, ending_chars=4).latch
    assert latch is not None
    return latch


#: Every latch the watchdog sets from a repair, as the report shows it beside any report.
LATCHES = {
    "unlatched": None,
    "spread-latch": _judged_latch(peer_lost=True),
    "did-not-hold-latch": _judged_latch(peer_lost=False),
    "interrupted-latch": _interrupted_latch(),
}


@pytest.mark.parametrize("latch", list(LATCHES.values()), ids=list(LATCHES))
@pytest.mark.parametrize("record", list(ENDED.values()), ids=list(ENDED))
def test_a_report_names_speakers_by_name_never_by_device_id(
    record: AccountRepairRecord, latch: RepairLatch | None
) -> None:
    body = _text(record, latch=latch).body
    assert TARGET.device_id not in body
    assert PEER.device_id not in body
    assert ("latched off until" in body) is (latch is not None)


def test_a_held_repair_reads_as_one_report() -> None:
    assert _text(ENDED["held"]).body == "\n".join(
        [
            "Preset repairs:",
            f"  Account ...{ACCOUNT[-4:]}: held",
            f"    Preset sharing is account-wide: one adopt into account ...{ACCOUNT[-4:]}'s copy reaches every"
            " speaker of the account.",
            f"    Written: button 3 ({SIX[2].name}) from {TARGET.name}",
            "    Outcome: every speaker of the account holds the written buttons",
            f"    {TARGET.name}: before {', '.join(f'{p.slot} {p.name}' for p in SIX)}; after unchanged",
            f"    {PEER.name}: before {', '.join(f'{p.slot} {p.name}' for p in SIX)}; after unchanged",
            "    Next repair of this account: not before 2026-09-27 20:16 UTC",
            "    Preset repair: on",
        ]
    )


def test_a_spread_names_who_lost_a_button_and_says_to_reset_a_change_of_ones_own() -> None:
    latch = RepairLatch(since=NOW, reason=LatchReason.SPREAD, detail=f"account ...{ACCOUNT[-4:]}: spread")
    message = _text(ENDED["spread"], latch=latch)
    assert f"    Outcome: {PEER.name} lost a button it held before the write" in message.body
    assert (
        "    If you changed a preset yourself in the window, reset with `soundtouch-watchdog repair-reset`. "
        "A speaker moved to another account or reset within the hour after the repair reads the same."
    ) in message.body
    assert (
        f"    Preset repair: latched off until `soundtouch-watchdog repair-reset`: account ...{ACCOUNT[-4:]}: spread"
        in (message.body)
    )
    assert message.urgent


def test_a_did_not_hold_says_a_speaker_moved_or_reset_reads_the_same() -> None:
    body = _text(ENDED["did-not-hold"]).body
    assert "A speaker moved to another account or reset within the hour after the repair reads the same." in body
    assert "If you changed a preset yourself" not in body


def test_a_given_up_repair_names_the_speakers_not_judged() -> None:
    body = _text(ENDED["given-up"]).body
    assert f"    Outcome: {PEER.name} not judged within 3600 s of the repair: given up" in body
    assert f"    {PEER.name}: before" in body
    assert body.count("after not judged") == 1


def test_an_interrupted_repair_names_every_speaker_of_the_account() -> None:
    # The write-ahead record read no presets, so the report has no buttons from before the write to
    # show; it still names every speaker the adopt may have reached.
    body = _text(ENDED["interrupted"]).body
    for speaker in (TARGET, PEER):
        assert f"    {speaker.name}: before not kept, the repair was interrupted; after not judged" in body


def _saved_form(repairs: AccountRepairs) -> dict[str, Any]:
    saved: dict[str, Any] = json.loads(
        json.dumps(document_of(replace(StoredState.fresh(), account_repairs=repairs)).saved_form())
    )
    return saved


def _loaded(saved: dict[str, Any]) -> AccountRepairs:
    return state_of(StateDocument.model_validate(saved)).account_repairs


def test_an_interrupted_repair_names_its_speakers_after_the_state_file_kept_it() -> None:
    # The kill comes after the write-ahead save; the next process loads that file and turns the
    # record interrupted.
    loaded = _loaded(_saved_form(AccountRepairs.empty().begun(account_plan(), at=NOW - 600)))
    repairs = _interrupted(loaded)
    notes = repair_notes(repairs, (), names=NAMES, held_back=repairs.held_back(now=NOW, policy=LIVE))
    assert {key.subject for key in notes} == {TARGET.device_id, PEER.device_id}
    body = _text(repairs.records[ACCOUNT]).body
    assert all(f"    {speaker.name}: before not kept" in body for speaker in (TARGET, PEER))


def test_a_write_ahead_record_saved_before_its_speakers_were_kept_still_loads() -> None:
    # A state file a build before the key wrote: the record loads, and names no speaker.
    saved = _saved_form(AccountRepairs.empty().begun(account_plan(), at=NOW - 600))
    record: dict[str, Any] = saved["account_repairs"]["records"][ACCOUNT]
    assert record.pop("account_speakers") == [TARGET.device_id, PEER.device_id]
    try:
        loaded = _loaded(saved)
    except ValidationError as refused:
        pytest.fail(f"a write-ahead record without the key is refused: {refused}")
    assert _interrupted(loaded).records[ACCOUNT].speakers == ()


def test_a_dry_run_says_what_it_would_have_adopted() -> None:
    assert f"    Written: nothing (dry run): would adopt button 3 into account ...{ACCOUNT[-4:]}'s copy" in (
        _text(ENDED["dry-run"]).body
    )


def test_a_dry_run_says_its_window_holds_back_a_dry_run_and_never_a_live_repair() -> None:
    # A dry-run record keeps only another dry run of the account from planning in the window; a site
    # switched live inside it repairs the account at once.
    assert (
        "    Next repair of this account: not before 2026-09-27 20:16 UTC for a dry run; a live repair does not "
        "wait for this one"
    ) in _text(ENDED["dry-run"]).body


@pytest.mark.parametrize(
    ("name", "urgent"), [(name, name in {"did-not-hold", "spread", "interrupted"}) for name in ENDED]
)
def test_only_a_report_that_latches_is_urgent(name: str, urgent: bool) -> None:
    assert _text(ENDED[name]).urgent is urgent


def test_a_repair_in_progress_or_with_a_speaker_pending_owes_no_report() -> None:
    running = _ended(RepairResult.IN_PROGRESS, before={})
    pending = replace(ENDED["held"], result=RepairResult.NOT_VERIFIED, pending_verify=(PEER.device_id,))
    for record in (running, pending, replace(ENDED["held"], reported=True)):
        repairs = AccountRepairs(records={ACCOUNT: record}, views={})
        assert owed_account_reports(repairs, names=NAMES, window_s=WINDOW_S, ending_chars=4) == ()


def test_a_delivery_marks_only_the_repair_it_carried() -> None:
    repairs = AccountRepairs(records={ACCOUNT: ENDED["held"]}, views={})
    carried = AccountRepairKey(ACCOUNT, ENDED["held"].at)
    assert mark_account_reported(repairs, [carried]).records[ACCOUNT].reported
    newer = AccountRepairs(records={ACCOUNT: replace(ENDED["held"], at=NOW)}, views={})
    assert not mark_account_reported(newer, [carried]).records[ACCOUNT].reported


def test_a_report_follows_the_digest_and_keeps_its_subject() -> None:
    digest = Message(subject="[home] soundtouch-watchdog: 1 alert", body="x", urgent=True)
    repairs = AccountRepairs(records={ACCOUNT: ENDED["held"]}, views={})
    reports = owed_account_reports(repairs, names=NAMES, window_s=WINDOW_S, ending_chars=4)
    combined = with_account_reports(digest, reports, site="home", tz=UTC)
    assert combined is not None
    assert combined.subject == "[home] soundtouch-watchdog: 1 alert; 1 preset repair"
    assert combined.urgent


def test_the_report_of_a_repair_dated_ahead_ends_its_window_with_the_hold() -> None:
    # Dated a day after the host's clock: the hold is counted from the pass that saw it so.
    ahead = AccountRepairs(records={ACCOUNT: replace(ENDED["held"], at=NOW + 86_400)}, views={})
    noted = ahead.with_times_ahead_noted(now=NOW)
    (report,) = owed_account_reports(noted, names=NAMES, window_s=WINDOW_S, ending_chars=4)
    assert (report.key.at, report.window_ends_at) == (NOW + 86_400, NOW + WINDOW_S)
