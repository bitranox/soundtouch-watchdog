"""What a store tells the owner: its report, and the notes on the ``short`` alert it answers for.

A store's report says where the store on the speaker's own buttons is judged (those buttons, the
service's copy read by every speaker of the account, and another speaker's own buttons only where it
held something on a written button before the store), and names what was stored to which speaker;
a did-not-hold names each speaker that lacks the station and where (``test_short_not_held``). Every
note of a store, or of a refusal of a short, goes on the speaker's ``short`` alert, never on its
``account-short`` one, so the alert the owner reads carries why its button was not stored. A short
refused for a reason no later pass lifts (the set differed, a peer missed a pass, no source) keeps
that reason on its alert, beside the alert's own fix line: the owner's alert-only cases (OQ-D).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC

import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import ACCOUNT, NOW, PEER, SIX, TARGET
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    RepairLatch,
    WrittenSlot,
)
from soundtouch_watchdog.domain.account_report import owed_account_reports, repair_notes, with_account_reports
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import Refusal, RefusalReason, RepairResult, StationKey
from soundtouch_watchdog.domain.watch import AlertKey

WINDOW_S = 6 * 3600
NAMES = {TARGET.device_id: TARGET.name, PEER.device_id: PEER.name}
BOTH = {TARGET.device_id: SIX, PEER.device_id: SIX}
SHORT_KEY = AlertKey(FindingKind.SHORT, TARGET.device_id)
ADOPT_KEY = AlertKey(FindingKind.ACCOUNT_SHORT, TARGET.device_id)
ENDING = f"...{ACCOUNT[-4:]}"


def _stored(result: RepairResult) -> AccountRepairRecord:
    return AccountRepairRecord(
        at=NOW - 600,
        result=result,
        target=TARGET.device_id,
        writes=(WrittenSlot(slot=3, station=StationKey.of_preset(SIX[2])),),
        before=BOTH,
        after=BOTH,
        pending_verify=(),
        detail=f"stored button 3 on {TARGET.name} of account {ENDING}",
        kind=FindingKind.SHORT,
    )


def _body(record: AccountRepairRecord) -> str:
    repairs = AccountRepairs(records={ACCOUNT: record}, views={})
    reports = owed_account_reports(repairs, names=NAMES, window_s=WINDOW_S, ending_chars=4)
    message = with_account_reports(None, reports, site="home", tz=UTC)
    assert message is not None
    return message.body


def test_a_held_store_says_what_was_stored_to_which_speaker_and_where_it_was_judged() -> None:
    body = _body(_stored(RepairResult.HELD))
    assert (
        f"    A store on {TARGET.name}'s own buttons is judged on them, on the service's copy read by every speaker "
        f"of account {ENDING}, and on another speaker's own buttons only where it held something on a written "
        "button before the store." in body
    )
    assert f"    Written: button 3 ({SIX[2].name}) to {TARGET.name}" in body
    assert "one adopt into" not in body
    assert "    Outcome: every speaker of the account holds the written buttons" in body


def test_a_store_that_did_not_hold_and_names_nobody_blames_no_speaker() -> None:
    # A record judged before it kept who lacked the station: no speaker is named in its place.
    body = _body(_stored(RepairResult.DID_NOT_HOLD))
    assert "    Outcome: a speaker's own buttons or the service's copy read by it lack a stored station" in body
    assert TARGET.name not in body.split("    Outcome:")[1].splitlines()[0]


def test_an_adopt_that_did_not_hold_keeps_its_own_wording() -> None:
    body = _body(replace(_stored(RepairResult.DID_NOT_HOLD), kind=FindingKind.ACCOUNT_SHORT))
    assert "    Outcome: the service's copy does not hold every written button" in body
    assert f"    Written: button 3 ({SIX[2].name}) from {TARGET.name}" in body


def test_a_store_that_did_not_hold_notes_the_short_alert_while_its_account_is_held_back() -> None:
    repairs = AccountRepairs(records={ACCOUNT: _stored(RepairResult.DID_NOT_HOLD)}, views={})
    notes = repair_notes(repairs, (), names=NAMES, held_back={ACCOUNT})
    assert set(notes) == {SHORT_KEY, AlertKey(FindingKind.SHORT, PEER.device_id)}
    assert notes[SHORT_KEY].startswith("the preset repair did-not-hold: ")


@pytest.mark.parametrize(
    "reason",
    [RefusalReason.SET_DIFFERED, RefusalReason.PEER_MISSED_PASS, RefusalReason.NO_SOURCE],
    ids=lambda reason: reason.value,
)
def test_a_short_refused_for_good_keeps_its_reason_on_the_short_alert(reason: RefusalReason) -> None:
    refused = Refusal(reason, TARGET.device_id, "button 3: why", kind=FindingKind.SHORT)
    notes = repair_notes(AccountRepairs.empty(), (refused,), names=NAMES, held_back=())
    assert notes == {SHORT_KEY: f"not repaired ({reason.value}): button 3: why"}


def test_a_short_refused_until_the_account_repair_ran_carries_no_note() -> None:
    # A thin copy is the account repair's first; once it ran, a later pass may store.
    refused = Refusal(
        RefusalReason.COPY_THIN, TARGET.device_id, "the account repair goes first", kind=FindingKind.SHORT
    )
    assert repair_notes(AccountRepairs.empty(), (refused,), names=NAMES, held_back=()) == {}


def test_a_short_refused_while_latched_points_at_the_latch_line_on_the_short_alert() -> None:
    latched = AccountRepairs(
        records={}, views={}, latch=RepairLatch(since=NOW, reason=LatchReason.SPREAD, detail="spread")
    )
    refused = Refusal(RefusalReason.LATCHED, TARGET.device_id, "latched", kind=FindingKind.SHORT)
    notes = repair_notes(latched, (refused,), names=NAMES, held_back=())
    assert set(notes) == {SHORT_KEY}
    assert "latched off" in notes[SHORT_KEY]


def test_an_adopt_s_refusal_still_notes_the_account_short_alert() -> None:
    refused = Refusal(RefusalReason.ACCOUNT_DIVERGES, TARGET.device_id, "the copies differ")
    notes = repair_notes(AccountRepairs.empty(), (refused,), names=NAMES, held_back=())
    assert set(notes) == {ADOPT_KEY}
