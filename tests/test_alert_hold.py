"""The account alert held behind a repair that may have written, and the alert's repair note.

A repair performed on the confirming pass is judged by the first regular pass old enough to judge
it. Its account's alert waits for that pass: a fault gone by then needs no alert (the repair's
report says what happened), and a fault still there alerts then, beside the report. The hold puts
off the alert only: the key keeps its streak and its confirmation, owes nothing from the held pass,
and is not left pending a recheck. An alert owed before the hold stays owed.

An alert whose account's last repair did not put the fault right (while account repair is latched
off or that repair's window is open), whose hold this pass released, or whose repair this pass was
refused for a reason a person must clear (account repair latched off included), says so in a
``Repair:`` line that names speakers by name.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC
from html import escape

import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import ACCOUNT, NOW, PEER, SIX, TARGET, account_plan
from soundtouch_watchdog.adapters.notifiers.html_mail import MailFooter, render_html
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairPolicy,
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    RepairLatch,
    WrittenSlot,
)
from soundtouch_watchdog.domain.account_report import STANDING_REFUSALS, repair_notes
from soundtouch_watchdog.domain.digest import DigestContext, compose_digest
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, Folded, UnreachableScope, confirm, fold, withheld
from soundtouch_watchdog.domain.readings import Preset
from soundtouch_watchdog.domain.repair_types import Refusal, RefusalReason, RepairResult, StationKey
from soundtouch_watchdog.domain.watch import AlertKey, KeyState

Presets = Mapping[str, tuple[Preset, ...]]

HOLD_S = 300
WINDOW_S = 6 * 3600
POLICY = AlertPolicy(
    thresholds=dict.fromkeys(FindingKind, 1),
    cooldown_s=3600,
    confirm_hold_s=HOLD_S,
    unreachable_scope=UnreachableScope.SPEAKER,
)
SHORT = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3")
OTHER = Finding(FindingKind.ACCOUNT_SHORT, PEER.device_id, PEER.name, "button(s) 3")
KEY = AlertKey.of(SHORT)
OTHER_KEY = AlertKey.of(OTHER)
SEEN = Observed(
    speakers={TARGET.device_id: frozenset(FindingKind), PEER.device_id: frozenset(FindingKind)},
    device_list=True,
    registry=True,
    registry_read=True,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=True,
)


def _confirming() -> tuple[dict[AlertKey, KeyState], Folded]:
    # The first pass arms the confirm hold; the pass one hold later confirms both keys.
    armed = fold({}, (SHORT, OTHER), SEEN, now=NOW, policy=POLICY)
    assert armed.alerts == ()
    keys = dict(armed.keys)
    return keys, fold(keys, (SHORT, OTHER), SEEN, now=NOW + HOLD_S, policy=POLICY)


def test_a_held_alert_is_put_off_and_owes_nothing_from_this_pass() -> None:
    prior, folded = _confirming()
    assert folded.alerts == (KEY, OTHER_KEY)
    held = withheld(folded, {KEY}, prior=prior)
    assert held.alerts == (OTHER_KEY,)
    assert held.keys[KEY].due_at is None
    assert held.keys[KEY].confirm_at == NOW + HOLD_S
    assert held.keys[KEY].streak == folded.keys[KEY].streak
    assert held.keys[OTHER_KEY] == folded.keys[OTHER_KEY]
    assert KEY not in held.pending


def test_the_next_regular_pass_alerts_a_fault_still_there() -> None:
    prior, folded = _confirming()
    held = withheld(folded, {KEY}, prior=prior)
    later = NOW + HOLD_S + 600
    assert KEY in fold(held.keys, (SHORT, OTHER), SEEN, now=later, policy=POLICY).alerts


def test_the_next_regular_pass_sends_nothing_for_a_fault_gone() -> None:
    prior, folded = _confirming()
    held = withheld(folded, {KEY}, prior=prior)
    later = fold(held.keys, (OTHER,), SEEN, now=NOW + HOLD_S + 600, policy=POLICY)
    assert KEY not in later.alerts
    assert KEY not in later.recoveries
    assert KEY not in later.keys


def test_a_recheck_alerts_a_held_key_so_a_recheck_pass_must_hold_it_again() -> None:
    # The pass layer keeps the hold on every pass until a regular one releases it: confirm alone
    # would make it due.
    prior, folded = _confirming()
    held = withheld(folded, {KEY}, prior=prior)
    rechecked = confirm(held.keys, (SHORT, OTHER), SEEN, now=NOW + HOLD_S + 30, policy=POLICY)
    assert KEY in rechecked.alerts
    assert KEY not in withheld(rechecked, {KEY}, prior=held.keys).alerts


def test_an_alert_owed_before_the_hold_stays_owed() -> None:
    prior, folded = _confirming()
    owed = {**prior, KEY: replace(folded.keys[KEY], due_at=NOW)}
    held = withheld(replace(folded, keys={**folded.keys, KEY: owed[KEY]}), {KEY}, prior=owed)
    assert held.keys[KEY].due_at == NOW
    assert KEY not in held.alerts


def test_nothing_held_leaves_the_fold_as_it_is() -> None:
    prior, folded = _confirming()
    assert withheld(folded, set(), prior=prior) is folded


# --- the repair note -----------------------------------------------------------------------------

WRITTEN = WrittenSlot(slot=3, station=StationKey.of_preset(SIX[2]))
BOTH = {TARGET.device_id: SIX, PEER.device_id: SIX}
NAMES = {TARGET.device_id: TARGET.name, PEER.device_id: PEER.name}
IDS = (TARGET.device_id, PEER.device_id)


def _record(result: RepairResult, *, after: Presets = BOTH, pending: tuple[str, ...] = ()) -> AccountRepairRecord:
    return AccountRepairRecord(
        at=NOW - 600,
        result=result,
        target=TARGET.device_id,
        writes=(WRITTEN,),
        before=BOTH,
        after=after,
        pending_verify=pending,
        detail="F0F000000002 no longer holds what it held before the write",
        reported=True,
    )


def _repairs(result: RepairResult, *, after: Presets = BOTH, pending: tuple[str, ...] = ()) -> AccountRepairs:
    return AccountRepairs(records={ACCOUNT: _record(result, after=after, pending=pending)}, views={})


LIVE = AccountRepairPolicy(enabled=True, dry_run=False, window_s=WINDOW_S, plan=None, ending_chars=4)


def _notes(
    repairs: AccountRepairs, refused: tuple[Refusal, ...] = (), *, released: frozenset[str] = frozenset()
) -> dict[AlertKey, str]:
    # The pass asks the window rule which accounts their record still holds back, as it does.
    held_back = repairs.held_back(now=NOW, policy=LIVE)
    return repair_notes(repairs, refused, names=NAMES, held_back=held_back, released=released)


# The peer lost the button in slot 1 it held before the write.
PEER_LOST: Presets = {TARGET.device_id: SIX, PEER.device_id: SIX[1:]}


#: A repair the watchdog was stopped in, as production leaves it: the write-ahead record, which has
#: read no presets yet, turned interrupted by the next load.
INTERRUPTED = AccountRepairs.empty().begun(account_plan(), at=NOW - 600).interrupted(now=NOW, ending_chars=4)


@pytest.mark.parametrize(
    ("repairs", "result", "said"),
    [
        (
            _repairs(RepairResult.DID_NOT_HOLD),
            RepairResult.DID_NOT_HOLD,
            "the service's copy does not hold every written button",
        ),
        (
            _repairs(RepairResult.SPREAD, after=PEER_LOST),
            RepairResult.SPREAD,
            f"{PEER.name} lost a button it held before the write",
        ),
        (
            INTERRUPTED,
            RepairResult.INTERRUPTED,
            "the watchdog stopped during the repair; any button it set out to write may be written",
        ),
    ],
    ids=["did-not-hold", "spread", "interrupted"],
)
def test_a_repair_that_did_not_put_the_fault_right_is_named_for_every_speaker_of_the_account(
    repairs: AccountRepairs, result: RepairResult, said: str
) -> None:
    notes = _notes(repairs, ())
    assert set(notes) == {KEY, OTHER_KEY}
    assert notes[KEY] == f"the preset repair {result.value}: {said}"
    assert not any(device_id in note for note in notes.values() for device_id in IDS)


def test_a_repair_that_held_gives_no_note() -> None:
    assert _notes(_repairs(RepairResult.HELD), ()) == {}


@pytest.mark.parametrize(
    ("after", "pending", "said"),
    [
        (BOTH, (PEER.device_id,), f"{PEER.name} is not judged yet: not read with the service's copy since the repair"),
        ({TARGET.device_id: SIX}, (), f"{PEER.name} not judged within 3600 s of the repair: given up"),
    ],
    ids=["pending", "given-up"],
)
def test_a_released_hold_carries_the_repair_s_outcome(after: Presets, pending: tuple[str, ...], said: str) -> None:
    repairs = _repairs(RepairResult.NOT_VERIFIED, after=after, pending=pending)
    assert _notes(repairs, ()) == {}
    notes = _notes(repairs, (), released=frozenset({ACCOUNT}))
    assert notes == dict.fromkeys((KEY, OTHER_KEY), f"the preset repair not-verified: {said}")


LATCH = RepairLatch(
    since=NOW - 60,
    reason=LatchReason.SPREAD,
    detail=f"account ...0001, preset repair spread: {PEER.name} lost a button it held before the write",
)


@pytest.mark.parametrize(
    ("latched", "age_s", "reported", "noted"),
    [
        (True, 600, True, True),
        (False, 600, True, True),
        (True, WINDOW_S, True, True),
        (False, WINDOW_S, True, False),
        (False, WINDOW_S, False, True),
    ],
    ids=["latched-in-window", "reset-in-window", "latched-after-window", "reset-after-window", "report-owed"],
)
def test_a_repair_note_stands_while_the_latch_the_window_or_the_owed_report_keeps_the_account_from_a_new_repair(
    latched: bool, age_s: int, reported: bool, noted: bool
) -> None:
    # Once the latch is reset, the window is over and the report is out, the next pass may repair
    # the account again, so a note of the old repair would name something no longer in its way.
    record = replace(_record(RepairResult.SPREAD, after=PEER_LOST), at=NOW - age_s, reported=reported)
    repairs = AccountRepairs(records={ACCOUNT: record}, views={}, latch=LATCH if latched else None)
    notes = _notes(repairs, ())
    assert bool(notes) is noted


def test_a_released_hold_is_noted_however_old_the_repair() -> None:
    record = replace(_record(RepairResult.NOT_VERIFIED, after={TARGET.device_id: SIX}), at=NOW - WINDOW_S)
    repairs = AccountRepairs(records={ACCOUNT: record}, views={})
    notes = _notes(repairs, (), released=frozenset({ACCOUNT}))
    assert set(notes) == {KEY, OTHER_KEY}


def test_an_alert_refused_for_the_latch_says_repair_is_latched_off_and_points_at_the_latch_line() -> None:
    # Why and how to reset is said once per message, in the latch line every digest of a latched
    # pass carries; a note per alert repeating it said it once per speaker.
    latched = Refusal(RefusalReason.LATCHED, TARGET.device_id, "repair is latched off")
    repairs = replace(AccountRepairs.empty(), latch=LATCH)
    notes = _notes(repairs, (latched,))
    assert notes == {KEY: "preset repair is latched off (the latch line below says why and how to reset it)"}
    assert LATCH.detail not in notes[KEY]


def test_a_standing_refusal_is_named_and_a_passing_one_is_not() -> None:
    standing = [Refusal(reason, TARGET.device_id, "seen") for reason in sorted(STANDING_REFUSALS, key=str)]
    passing = Refusal(RefusalReason.NOT_QUIET, PEER.device_id, "the account changed")
    notes = _notes(AccountRepairs.empty(), (*standing, passing))
    assert set(notes) == {KEY}
    for reason in STANDING_REFUSALS:
        assert f"not repaired ({reason.value}): seen" in notes[KEY]


def test_the_standing_refusals_are_those_a_person_must_clear() -> None:
    assert {reason.name for reason in STANDING_REFUSALS} == {
        "FOREIGN_LOCATION",
        "ACCOUNT_DIVERGES",
        "HOST_MISMATCH",
        "NO_SOURCE",
        "BUDGET_TOO_SMALL",
        "SET_DIFFERED",
        "PEER_MISSED_PASS",
    }


def test_a_plan_no_budget_carries_is_named_and_one_the_pass_ran_short_for_is_not() -> None:
    # No pass ever repairs the first until a person raises the budget; the second clears on a pass
    # whose clock step leaves more, so a note would change every pass.
    never = Refusal(RefusalReason.BUDGET_TOO_SMALL, TARGET.device_id, "needs 155 s, more than the budget")
    short = Refusal(RefusalReason.NO_TIME, PEER.device_id, "needs 95 s, 40 s left")
    notes = _notes(AccountRepairs.empty(), (never, short))
    assert notes == {KEY: "not repaired (budget-too-small): needs 155 s, more than the budget"}


def test_the_alert_says_why_repair_did_not_put_it_right_in_text_and_html() -> None:
    _prior, folded = _confirming()
    notes = _notes(_repairs(RepairResult.DID_NOT_HOLD), ())
    context = DigestContext(
        site="home",
        accounts={TARGET.device_id: ACCOUNT, PEER.device_id: ACCOUNT},
        account_ending_chars=4,
        tz=UTC,
        repair_notes=notes,
    )
    message = compose_digest(folded, context)
    assert message is not None
    said = "the preset repair did-not-hold: the service's copy does not hold every written button"
    assert f"      Repair: {said}" in message.body
    assert message.document is not None
    page = render_html(message.document, footer=MailFooter(host="pi", version="9.9.9", notifier="email"))
    assert f"Repair: {escape(said)}" in page


def test_an_alert_without_a_note_has_no_repair_line() -> None:
    _prior, folded = _confirming()
    context = DigestContext(site="home", accounts={TARGET.device_id: ACCOUNT}, account_ending_chars=4)
    message = compose_digest(folded, context)
    assert message is not None
    assert "Repair:" not in message.body
