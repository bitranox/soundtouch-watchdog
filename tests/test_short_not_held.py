"""A store that did not hold names each speaker that lacks the station, and where it lacks it.

A store is judged on the service's copy read through every speaker of the account, on the target's
own buttons, and on the own buttons of every other speaker that held something on a written button
before the store. Whether the account's share passes a stored preset on to a speaker that lacked
the button is not known, so such a speaker still lacking it after the store is no verdict on the
store: it stays its own short. When a judged place lacks a written station the store did not hold,
and every line that tells it (the verdict's detail, the outcome line, and with it the report and
the latch) names that speaker and the place: its own buttons, the copy read through it, or both.
Driven through :func:`judge_repair` with the readings a regular pass takes, and through the state
file for the record it keeps.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC
from typing import TYPE_CHECKING

import pydantic_core
import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    NOW,
    PEER,
    SIX,
    STREAMS,
    TARGET,
    orion_preset,
    orion_rows,
    speaker_reading,
)
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.state import StoredState
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairRecord,
    AccountRepairs,
    WrittenSlot,
    judge_repair,
    judged_latch,
    outcome_line,
    spread_speakers,
)
from soundtouch_watchdog.domain.account_report import owed_account_reports, repair_notes, with_account_reports
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import RepairResult, StationKey
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.domain.readings import Preset, StoredRow

MIN_AGE_S = 70
NAMES = {TARGET.device_id: TARGET.name, PEER.device_id: PEER.name}
FULL = orion_rows()
WITHOUT_3 = tuple(p for p in SIX if p.slot != 3)
#: Button 3 holding another station than the one the store writes there.
OTHER_3 = (*WITHOUT_3, orion_preset(3, STREAMS[0]))
WRITTEN = WrittenSlot(3, StationKey.of_preset(SIX[2]))


def _store(
    kind: FindingKind = FindingKind.SHORT, *, peer_before: tuple[Preset, ...] = WITHOUT_3
) -> AccountRepairRecord:
    # The target lacked button 3 before the store, which went to its own buttons; the peer held
    # ``peer_before`` (by default it lacked button 3 too).
    return AccountRepairRecord(
        at=NOW - 100,
        result=RepairResult.NOT_VERIFIED,
        target=TARGET.device_id,
        writes=(WRITTEN,),
        before={TARGET.device_id: WITHOUT_3, PEER.device_id: peer_before},
        after={},
        pending_verify=(PEER.device_id, TARGET.device_id),
        detail="",
        holds_alert=True,
        kind=kind,
    )


def _judged(
    target: tuple[tuple[Preset, ...], tuple[StoredRow, ...]],
    peer: tuple[tuple[Preset, ...], tuple[StoredRow, ...]],
    *,
    kind: FindingKind = FindingKind.SHORT,
    peer_before: tuple[Preset, ...] = WITHOUT_3,
) -> AccountRepairRecord:
    readings = {
        TARGET.device_id: speaker_reading(TARGET, presets=target[0], rows=target[1]),
        PEER.device_id: speaker_reading(PEER, presets=peer[0], rows=peer[1]),
    }
    return judge_repair(_store(kind, peer_before=peer_before), readings, now=NOW, min_age_s=MIN_AGE_S)


def _report(record: AccountRepairRecord) -> str:
    repairs = AccountRepairs(records={ACCOUNT: record}, views={})
    reports = owed_account_reports(repairs, names=NAMES, window_s=6 * 3600, ending_chars=4)
    message = with_account_reports(None, reports, site="home", tz=UTC)
    assert message is not None
    return message.body


def _latch(record: AccountRepairRecord) -> str:
    latch = judged_latch(ACCOUNT, record, NAMES, now=NOW, ending_width=6)
    assert latch is not None
    return latch.detail


@pytest.mark.parametrize(
    ("target", "peer", "peer_before", "detail", "outcome"),
    [
        pytest.param(
            (SIX, FULL),
            (OTHER_3, FULL),
            OTHER_3,
            f"{PEER.device_id}'s own buttons lack a written station",
            f"{PEER.name}'s own buttons lack a written station",
            id="a-peer-s-buttons-still-hold-the-station-the-store-did-not-replace",
        ),
        pytest.param(
            (WITHOUT_3, FULL),
            (SIX, FULL),
            WITHOUT_3,
            f"{TARGET.device_id}'s own buttons lack a written station",
            f"{TARGET.name}'s own buttons lack a written station",
            id="the-target-s-buttons",
        ),
        pytest.param(
            (SIX, FULL),
            (SIX, orion_rows(3)),
            WITHOUT_3,
            f"the service's copy read by {PEER.device_id} lacks a written station",
            f"the service's copy read by {PEER.name} lacks a written station",
            id="the-copy-read-through-a-peer",
        ),
        pytest.param(
            (SIX, FULL),
            (WITHOUT_3, orion_rows(3)),
            WITHOUT_3,
            f"the service's copy read by {PEER.device_id} lacks a written station",
            f"the service's copy read by {PEER.name} lacks a written station",
            id="the-copy-read-through-a-peer-that-lacked-the-button-before",
        ),
        pytest.param(
            (SIX, FULL),
            (OTHER_3, orion_rows(3)),
            OTHER_3,
            f"{PEER.device_id}'s own buttons and the service's copy read by it lack a written station",
            f"{PEER.name}'s own buttons and the service's copy read by it lack a written station",
            id="a-peer-s-buttons-and-its-copy",
        ),
        pytest.param(
            (WITHOUT_3, FULL),
            (SIX, orion_rows(3)),
            WITHOUT_3,
            f"{TARGET.device_id}'s own buttons lack a written station; "
            f"the service's copy read by {PEER.device_id} lacks a written station",
            f"{TARGET.name}'s own buttons lack a written station; "
            f"the service's copy read by {PEER.name} lacks a written station",
            id="each-speaker-its-own-cause",
        ),
    ],
)
def test_a_store_that_did_not_hold_names_who_lacks_the_station_and_where(
    target: tuple[tuple[Preset, ...], tuple[StoredRow, ...]],
    peer: tuple[tuple[Preset, ...], tuple[StoredRow, ...]],
    peer_before: tuple[Preset, ...],
    detail: str,
    outcome: str,
) -> None:
    judged = _judged(target, peer, peer_before=peer_before)
    assert judged.result is RepairResult.DID_NOT_HOLD
    assert judged.detail == detail
    assert outcome_line(judged, NAMES) == outcome
    assert _latch(judged) == f"account ...000001, preset repair did-not-hold: {outcome}"
    assert f"    Outcome: {outcome}" in _report(judged)


def test_a_store_judged_held_names_nobody() -> None:
    judged = _judged((SIX, FULL), (SIX, FULL))
    assert judged.result is RepairResult.HELD
    assert outcome_line(judged, NAMES) == "every speaker of the account holds the written buttons"


def test_a_peer_that_lacked_the_button_before_the_store_and_still_lacks_it_does_not_judge_the_store() -> None:
    # Both lacked button 3; the store put the target right, the share did not reach the peer.
    # The peer stays its own short for a later pass; the store held, and nothing latches.
    judged = _judged((SIX, FULL), (WITHOUT_3, FULL))
    assert judged.result is RepairResult.HELD
    assert judged.not_held == {}
    assert judged_latch(ACCOUNT, judged, NAMES, now=NOW, ending_width=6) is None


def test_a_store_that_held_while_a_peer_still_lacks_the_button_says_what_it_was_judged_on() -> None:
    # Same input: the held outcome must not claim every speaker holds the button the peer lacks.
    judged = _judged((SIX, FULL), (WITHOUT_3, FULL))
    judged_on = "own buttons and the service's copy read by every speaker hold the written buttons"
    unjudged = "lacked button 3 before the store and still lacks it: no verdict on the store"
    outcome = f"{TARGET.name}'s {judged_on}; {PEER.name} {unjudged}"
    assert judged.detail == f"{TARGET.device_id}'s {judged_on}; {PEER.device_id} {unjudged}"
    assert outcome_line(judged, NAMES) == outcome
    assert f"    Outcome: {outcome}" in _report(judged)
    repairs = AccountRepairs(records={ACCOUNT: judged}, views={})
    notes = repair_notes(repairs, (), names=NAMES, held_back=(), released={ACCOUNT})
    assert notes[AlertKey(FindingKind.SHORT, PEER.device_id)] == f"the preset repair held: {outcome}"


def test_a_held_store_names_every_button_a_peer_still_lacks_and_an_adopt_keeps_its_wording() -> None:
    without_3_4 = tuple(p for p in SIX if p.slot not in {3, 4})
    record = replace(
        _store(peer_before=without_3_4),
        result=RepairResult.HELD,
        writes=(WRITTEN, WrittenSlot(4, StationKey.of_preset(SIX[3]))),
        before={TARGET.device_id: without_3_4, PEER.device_id: without_3_4},
        after={TARGET.device_id: SIX, PEER.device_id: without_3_4},
        pending_verify=(),
    )
    assert outcome_line(record, NAMES).endswith(
        f"; {PEER.name} lacked buttons 3, 4 before the store and still lacks them: no verdict on the store"
    )
    adopt = replace(record, kind=FindingKind.ACCOUNT_SHORT)
    assert outcome_line(adopt, NAMES) == "every speaker of the account holds the written buttons"


def test_a_peer_that_held_the_station_and_lost_it_after_the_store_latches_naming_it() -> None:
    # An overwrite never passes: the peer held the written station on button 3 before the store.
    judged = _judged((SIX, FULL), (WITHOUT_3, FULL), peer_before=SIX)
    assert judged.result is RepairResult.SPREAD
    assert spread_speakers(judged) == (PEER.device_id,)
    assert (
        _latch(judged) == f"account ...000001, preset repair spread: {PEER.name} lost a button it held before the write"
    )


def test_an_adopt_that_did_not_hold_keeps_its_own_outcome_and_says_where_in_its_detail() -> None:
    judged = _judged((SIX, FULL), (SIX, orion_rows(3)), kind=FindingKind.ACCOUNT_SHORT)
    assert judged.result is RepairResult.DID_NOT_HOLD
    assert judged.detail == f"the service's copy read by {PEER.device_id} lacks a written station"
    assert outcome_line(judged, NAMES) == "the service's copy does not hold every written button"


def _store_file(tmp_path: Path) -> FileStateStore:
    store = FileStateStore(tmp_path / "state.json", clock=FixedClock(NOW), create=True)
    with store.lock():
        store.load()
    return store


def _saved(store: FileStateStore, record: AccountRepairRecord) -> dict[str, object]:
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=AccountRepairs(records={ACCOUNT: record}, views={})))
    document = pydantic_core.from_json(store.path.read_bytes())
    return document["account_repairs"]["records"][ACCOUNT]


def test_who_lacks_the_station_survives_a_reload_and_a_record_naming_nobody_writes_no_key(tmp_path: Path) -> None:
    judged = _judged((SIX, FULL), (OTHER_3, FULL), peer_before=OTHER_3)
    store = _store_file(tmp_path)
    assert _saved(store, judged).get("not_held") == {PEER.device_id: "buttons"}
    with store.lock():
        loaded = store.load().account_repairs.records[ACCOUNT]
    assert outcome_line(loaded, NAMES) == f"{PEER.name}'s own buttons lack a written station"
    assert "not_held" not in _saved(store, _judged((SIX, FULL), (SIX, FULL)))
    adopt = _judged((SIX, FULL), (SIX, orion_rows(3)), kind=FindingKind.ACCOUNT_SHORT)
    assert "not_held" not in _saved(store, adopt)
