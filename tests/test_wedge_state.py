"""Wedge records in the state: the latch, the account's window, the load, the judgement and the file.

The wedge repairs live in ``AccountRepairs`` beside the account repairs, so they share the latch,
the write-ahead turned interrupted at load and the held alerts. Driven through the real methods
and the real file store; the rollback test reads the file with a copy of the previous build's model.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pydantic_core
import pytest
from pydantic import BaseModel

from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.state import StoredState
from soundtouch_watchdog.domain.account_repair import (
    GIVE_UP_AFTER_S,
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    RepairLatch,
    WedgeEntry,
)
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.readings import DeviceRef, NowPlaying, SpeakerInfo, SpeakerReading
from soundtouch_watchdog.domain.repair_types import RefusalReason, RepairResult
from soundtouch_watchdog.domain.watch import AlertKey
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgePolicy, WedgeRecord, WedgeResult, judge_wedge

if TYPE_CHECKING:
    from pathlib import Path

NOW = 1_790_519_120
TARGET = "F0F000000001"
ACCOUNT = "ACCOUNT-0001"
LIVE = WedgePolicy(enabled=True, dry_run=False, window_s=21_600, back_off_s=70, settle_s=5)
DRY = replace(LIVE, dry_run=True)
NONE_KNOWN: frozenset[str] = frozenset()
PRESSED = WedgeRecord(at=NOW, name="Speaker 1", account=ACCOUNT, result=WedgeResult.PRESSED, after=AfterPress.STANDBY)
IN_PROGRESS = WedgeRecord(at=NOW, name="Speaker 1", account=ACCOUNT, result=WedgeResult.IN_PROGRESS)
DRY_CLEARED = WedgeRecord(at=NOW, name="Speaker 1", account=ACCOUNT, result=WedgeResult.CLEARED, dry_reads=True)
WOKE = WedgeRecord(
    at=NOW,
    name="Speaker 1",
    account=ACCOUNT,
    result=WedgeResult.WOKE,
    after=AfterPress.ZONE,
    playing_device="F0F000000009",
    detail="it plays the house zone's stream after the press",
)
STUCK = WedgeRecord(
    at=NOW,
    name="Speaker 1",
    account=ACCOUNT,
    result=WedgeResult.DID_NOT_HOLD,
    after=AfterPress.STILL_WEDGED,
    detail="the speaker still reads wedged",
    reported=True,
)


def _account_record(result: RepairResult, *, at: int, pending: bool = False) -> AccountRepairRecord:
    return AccountRepairRecord(
        at=at,
        result=result,
        target=TARGET,
        writes=(),
        before={TARGET: ()} if pending else {},
        after={},
        pending_verify=(TARGET,) if pending else (),
        detail="",
    )


def _repairs(**wedges: WedgeRecord) -> AccountRepairs:
    return AccountRepairs(records={}, views={}, wedges=wedges)


# --- may the speaker be pressed --------------------------------------------------------------------


def test_the_latch_refuses_a_press_first() -> None:
    latch = RepairLatch(since=NOW, reason=LatchReason.SPREAD, detail="spread")
    refusal = AccountRepairs(records={}, views={}, latch=latch).press_problem(TARGET, ACCOUNT, now=NOW, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.LATCHED


@pytest.mark.parametrize(
    ("record", "policy", "refused"),
    [
        pytest.param(_account_record(RepairResult.IN_PROGRESS, at=0), LIVE, True, id="in-progress-however-old"),
        pytest.param(
            _account_record(RepairResult.NOT_VERIFIED, at=NOW - LIVE.window_s, pending=True),
            LIVE,
            True,
            id="awaits-verify-past-window",
        ),
        pytest.param(_account_record(RepairResult.HELD, at=NOW - LIVE.window_s + 1), LIVE, True, id="in-window"),
        pytest.param(_account_record(RepairResult.HELD, at=NOW - LIVE.window_s), LIVE, False, id="window-ended"),
        pytest.param(_account_record(RepairResult.DRY_RUN, at=NOW), LIVE, False, id="dry-run-for-live"),
        pytest.param(_account_record(RepairResult.DRY_RUN, at=NOW), DRY, True, id="dry-run-for-dry"),
    ],
)
def test_an_account_repair_of_the_speaker_s_account_holds_the_press_back(
    record: AccountRepairRecord, policy: WedgePolicy, refused: bool
) -> None:
    repairs = AccountRepairs(records={ACCOUNT: record}, views={})
    refusal = repairs.press_problem(TARGET, ACCOUNT, now=NOW, policy=policy)
    assert (refusal is not None) is refused
    if refusal is not None:
        assert refusal.reason is RefusalReason.IN_WINDOW


def test_a_speaker_with_no_account_is_judged_by_its_own_record_only() -> None:
    repairs = AccountRepairs(records={ACCOUNT: _account_record(RepairResult.IN_PROGRESS, at=NOW)}, views={})
    assert repairs.press_problem(TARGET, None, now=NOW, policy=LIVE) is None


def test_the_speaker_s_own_press_holds_it_back() -> None:
    refusal = _repairs(**{TARGET: PRESSED}).press_problem(TARGET, ACCOUNT, now=NOW + 10**6, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.IN_WINDOW
    assert _repairs(**{TARGET: PRESSED}).press_problem("F0F000000002", ACCOUNT, now=NOW, policy=LIVE) is None


def test_a_press_that_did_not_clear_holds_its_speaker_until_it_is_released() -> None:
    held = _repairs(**{TARGET: STUCK})
    refusal = held.press_problem(TARGET, ACCOUNT, now=NOW + 10**7, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.HELD_UNTIL_RELEASED
    assert held.press_problem("F0F000000002", ACCOUNT, now=NOW, policy=LIVE) is None
    assert held.hold_released(TARGET).press_problem(TARGET, ACCOUNT, now=NOW + 10**7, policy=LIVE) is None


def test_a_release_ends_only_the_named_speaker_s_hold_and_keeps_every_record() -> None:
    other, pressed = "F0F000000002", "F0F000000003"
    held = _repairs(**{TARGET: STUCK, other: STUCK, pressed: PRESSED})
    assert held.held_speakers() == (WedgeEntry(TARGET, STUCK), WedgeEntry(other, STUCK))
    released = held.hold_released(TARGET)
    assert released.held_speakers() == (WedgeEntry(other, STUCK),)
    assert released.wedges[TARGET].released
    assert replace(released.wedges[TARGET], released=False) == STUCK
    assert released.wedges[pressed] == PRESSED
    assert released.hold_released(TARGET) == released
    # A speaker that holds nothing, or is unknown, releases nothing.
    assert released.hold_released(pressed) == released
    assert released.hold_released("F0F0000000FF") == released


# --- recorded, interrupted, judged ------------------------------------------------------------------


def test_a_speaker_that_woke_latches_and_a_first_latch_is_kept() -> None:
    latched = AccountRepairs.empty().wedge_recorded(TARGET, WOKE)
    # The latch names the zone's speaker by the device id the record keeps.
    detail = f"{WOKE.detail} (F0F000000009)"
    assert latched.latch == RepairLatch(since=NOW, reason=LatchReason.WOKE_AFTER_PRESS, detail=detail)
    earlier = RepairLatch(since=1, reason=LatchReason.SPREAD, detail="spread")
    kept = AccountRepairs(records={}, views={}, latch=earlier).wedge_recorded(TARGET, WOKE)
    assert kept.latch == earlier


@pytest.mark.parametrize("record", [IN_PROGRESS, PRESSED], ids=["write-ahead", "pressed"])
def test_a_record_that_did_not_wake_the_speaker_latches_nothing(record: WedgeRecord) -> None:
    recorded = AccountRepairs.empty().wedge_recorded(TARGET, record)
    assert recorded.latch is None
    assert recorded.wedges == {TARGET: record}


def test_a_press_left_in_progress_is_interrupted_at_load_and_latches() -> None:
    loaded = _repairs(**{TARGET: IN_PROGRESS})
    # A press is never shown as an account repair: it has its own list.
    assert loaded.in_progress() == ()
    assert [(press.device_id, press.name, press.at) for press in loaded.presses_in_progress()] == [
        (TARGET, "Speaker 1", NOW)
    ]
    after = loaded.interrupted(now=NOW + 60, ending_chars=4)
    assert after.wedges[TARGET].result is WedgeResult.INTERRUPTED
    assert after.latch is not None
    assert (after.latch.reason, after.latch.detail) == (
        LatchReason.INTERRUPTED,
        "the POWER press on Speaker 1 was interrupted",
    )
    assert after.presses_in_progress() == ()


def test_an_interrupted_account_repair_and_press_are_named_together() -> None:
    loaded = AccountRepairs(
        records={ACCOUNT: _account_record(RepairResult.IN_PROGRESS, at=NOW)}, views={}, wedges={TARGET: IN_PROGRESS}
    )
    latch = loaded.interrupted(now=NOW, ending_chars=4).latch
    assert latch is not None
    assert (
        latch.detail == "the repair of account(s) ...0001 was interrupted; the POWER press on Speaker 1 was interrupted"
    )


def _reading(*, wedged: bool) -> SpeakerReading:
    device = DeviceRef("192.0.2.11", TARGET, "Speaker 1")
    info = SpeakerInfo(TARGET, "Speaker 1", ACCOUNT, "http://192.0.2.10:8000")
    playing = NowPlaying("SETUP" if wedged else "STANDBY", TARGET)
    return SpeakerReading(device, reachable=True, info=info, radio_ready=True, wedged=wedged, playing=playing)


@pytest.mark.parametrize(
    ("wedged", "expected"), [(False, WedgeResult.HELD), (True, WedgeResult.DID_NOT_HOLD)], ids=["held", "not-held"]
)
def test_a_regular_pass_judges_a_press_held_or_not_and_neither_latches(wedged: bool, expected: WedgeResult) -> None:
    judged = _repairs(**{TARGET: PRESSED}).judged(
        {TARGET: _reading(wedged=wedged)}, now=NOW + 70, min_age_s=70, ending_chars=4
    )
    assert judged.wedges[TARGET].result is expected
    assert judged.latch is None


def test_a_press_left_unread_a_regular_pass_reads_in_the_zone_woke_and_latches_from_that_pass() -> None:
    zone = replace(_reading(wedged=False), playing=NowPlaying("LOCAL_INTERNET_RADIO", "F0F000000009"))
    unread = replace(PRESSED, after=AfterPress.UNREAD)
    judged = _repairs(**{TARGET: unread}).judged({TARGET: zone}, now=NOW + 70, min_age_s=70, ending_chars=4)
    woke = judged.wedges[TARGET]
    assert (woke.result, woke.after, woke.playing_device) == (WedgeResult.WOKE, AfterPress.ZONE, "F0F000000009")
    assert judged.latch is not None
    assert (judged.latch.since, judged.latch.reason) == (NOW + 70, LatchReason.WOKE_AFTER_PRESS)
    assert judged.latch.detail.endswith("(F0F000000009)")


def test_a_press_unread_is_given_up_after_the_account_repair_s_span() -> None:
    repairs = _repairs(**{TARGET: PRESSED})
    waiting = repairs.judged({}, now=NOW + GIVE_UP_AFTER_S - 1, min_age_s=70, ending_chars=4)
    given_up = repairs.judged({}, now=NOW + GIVE_UP_AFTER_S, min_age_s=70, ending_chars=4)
    assert (waiting.wedges[TARGET].result, given_up.wedges[TARGET].result) == (
        WedgeResult.PRESSED,
        WedgeResult.NOT_VERIFIED,
    )


def test_a_press_holds_its_speaker_s_wedged_alert_until_its_verdict() -> None:
    assert _repairs(**{TARGET: PRESSED}).held_keys() == {AlertKey(FindingKind.WEDGED, TARGET)}
    held = replace(PRESSED, result=WedgeResult.HELD)
    assert _repairs(**{TARGET: held}).held_keys() == frozenset()


@pytest.mark.parametrize(
    ("record", "accounts", "now", "kept"),
    [
        pytest.param(
            replace(PRESSED, result=WedgeResult.HELD, reported=True),
            frozenset({ACCOUNT}),
            NOW + 10**7,
            False,
            id="account-still-known",
        ),
        pytest.param(
            replace(PRESSED, result=WedgeResult.HELD, reported=True), NONE_KNOWN, NOW + 10**7, False, id="gone"
        ),
        pytest.param(replace(PRESSED, result=WedgeResult.HELD), NONE_KNOWN, NOW + 10**7, True, id="report-owed"),
        pytest.param(PRESSED, NONE_KNOWN, NOW + 10**7, True, id="awaits-verdict"),
        pytest.param(STUCK, NONE_KNOWN, NOW + 10**7, True, id="holds-its-speaker"),
        pytest.param(
            replace(PRESSED, result=WedgeResult.HELD, reported=True),
            NONE_KNOWN,
            NOW + LIVE.window_s - 1,
            True,
            id="window",
        ),
    ],
)
def test_a_wedge_record_is_dropped_only_when_nothing_needs_it(
    record: WedgeRecord, accounts: frozenset[str], now: int, kept: bool
) -> None:
    pruned = _repairs(**{TARGET: record}).pruned(accounts=accounts, now=now, window_s=LIVE.window_s)
    assert (TARGET in pruned.wedges) is kept


def test_a_released_speaker_s_record_is_dropped_like_any_ended_press() -> None:
    released = _repairs(**{TARGET: STUCK}).hold_released(TARGET)
    assert TARGET in released.pruned(accounts=NONE_KNOWN, now=NOW + LIVE.window_s - 1, window_s=LIVE.window_s).wedges
    assert TARGET not in released.pruned(accounts=NONE_KNOWN, now=NOW + LIVE.window_s, window_s=LIVE.window_s).wedges


def _behind(record: WedgeRecord, *, first: int, last: int) -> WedgeRecord:
    """The press as two passes saw it whose clocks, ``first`` and ``last``, both read before its time."""
    noted = _repairs(**{TARGET: record}).with_times_ahead_noted(now=first).with_times_ahead_noted(now=last)
    return noted.wedges[TARGET]


@pytest.mark.parametrize(
    ("record", "policy", "hold_s"),
    [
        (PRESSED, LIVE, LIVE.window_s),
        (replace(PRESSED, result=WedgeResult.DRY_RUN, after=None), DRY, DRY.window_s),
        (replace(PRESSED, result=WedgeResult.PRESS_FAILED, after=None), LIVE, LIVE.back_off_s),
    ],
    ids=["pressed", "dry-run", "press-failed"],
)
def test_a_press_dated_ahead_holds_its_speaker_once_from_the_first_look(
    record: WedgeRecord, policy: WedgePolicy, hold_s: int
) -> None:
    # Dated ten windows ahead, by a clock that was corrected since.
    first = NOW - 10 * LIVE.window_s
    noted = _behind(record, first=first, last=first + 60)
    assert (noted.at, noted.window_end(policy)) == (NOW, first + hold_s)
    assert noted.kept(now=first + LIVE.window_s - 1, window_s=LIVE.window_s)


def test_an_ended_press_dated_ahead_is_dropped_one_window_after_the_first_look() -> None:
    first = NOW - 10 * LIVE.window_s
    ended = replace(PRESSED, result=WedgeResult.HELD, reported=True)
    noted = _behind(ended, first=first, last=first + LIVE.window_s)
    assert not noted.kept(now=first + LIVE.window_s, window_s=LIVE.window_s)


@pytest.mark.parametrize(
    ("record", "said"),
    [
        (IN_PROGRESS, "the press {when} has not ended"),
        (STUCK, "the did-not-hold press {when} did not clear it; release-speaker releases it"),
        (replace(PRESSED, result=WedgeResult.HELD), "the held wedge repair is {when}"),
    ],
    ids=["in-progress", "stuck", "window"],
)
def test_a_refusal_never_gives_a_press_a_negative_age(record: WedgeRecord, said: str) -> None:
    now = NOW - 3600
    refusal = _behind(record, first=now, last=now).window_problem(TARGET, now=now, policy=LIVE)
    assert refusal is not None
    assert refusal.detail == said.format(when="dated 3600 s after this host's time (its clock was ahead or is behind)")


@pytest.mark.parametrize(
    ("after_s", "result"), [(60, WedgeResult.PRESSED), (120, WedgeResult.HELD)], ids=["young", "of-age"]
)
def test_a_press_dated_ahead_is_judged_by_its_age_since_the_first_look(after_s: int, result: WedgeResult) -> None:
    first = NOW - 10 * LIVE.window_s
    noted = _behind(PRESSED, first=first, last=first + after_s)
    judged = judge_wedge(
        noted, _reading(wedged=False), now=first + after_s, min_age_s=120, give_up_after_s=GIVE_UP_AFTER_S
    )
    assert judged.result is result


def test_a_press_dated_ahead_and_never_read_is_given_up_an_hour_after_the_first_look() -> None:
    first = NOW - 10 * LIVE.window_s
    for after_s, given_up in ((GIVE_UP_AFTER_S - 1, False), (GIVE_UP_AFTER_S, True)):
        noted = _behind(PRESSED, first=first, last=first + after_s)
        judged = judge_wedge(noted, None, now=first + after_s, min_age_s=120, give_up_after_s=GIVE_UP_AFTER_S)
        assert (judged.result is not WedgeResult.PRESSED) is given_up


def test_a_press_s_note_goes_once_its_own_time_is_a_window_old() -> None:
    owed = replace(PRESSED, reported=False)
    noted = _repairs(**{TARGET: _behind(owed, first=NOW - 3600, last=NOW - 3000)})
    for now, kept in ((NOW + LIVE.window_s - 1, True), (NOW + LIVE.window_s, False)):
        pruned = noted.pruned(accounts=NONE_KNOWN, now=now, window_s=LIVE.window_s).wedges[TARGET]
        assert (pruned.ahead is not None) is kept


# --- the state file ---------------------------------------------------------------------------------


def _store(tmp_path: Path) -> FileStateStore:
    store = FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(NOW), create=True)
    with store.lock():
        store.load()
    return store


@pytest.mark.parametrize(
    ("record", "release"),
    [(IN_PROGRESS, False), (PRESSED, False), (WOKE, False), (STUCK, False), (STUCK, True), (DRY_CLEARED, False)],
    ids=["write-ahead", "pressed", "woke", "held", "released", "dry-run-cleared"],
)
def test_a_wedge_record_survives_a_reload(tmp_path: Path, record: WedgeRecord, release: bool) -> None:
    repairs = AccountRepairs.empty().wedge_recorded(TARGET, record)
    if release:
        repairs = repairs.hold_released(TARGET)
    store = _store(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=repairs))
    with store.lock():
        assert store.load().account_repairs == repairs


class _PreviousAccountRepairs(BaseModel, extra="forbid"):
    """The account repairs as the build before the wedge repair reads them: no ``wedges`` key."""

    records: dict[str, Any] = {}
    views: dict[str, Any] = {}
    latch: dict[str, Any] | None = None


def test_account_repairs_without_a_press_save_what_the_previous_build_reads(tmp_path: Path) -> None:
    latch = RepairLatch(since=NOW, reason=LatchReason.SPREAD, detail="spread")
    store = _store(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=AccountRepairs(records={}, views={}, latch=latch)))
    saved = pydantic_core.from_json(store.path.read_bytes())["account_repairs"]
    assert set(saved) <= set(_PreviousAccountRepairs.model_fields)
    _PreviousAccountRepairs.model_validate(saved)


def test_a_press_is_saved_under_wedges(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=_repairs(**{TARGET: PRESSED})))
    saved = pydantic_core.from_json(store.path.read_bytes())["account_repairs"]
    assert saved["wedges"][TARGET] == {
        "at": NOW,
        "name": "Speaker 1",
        "account": ACCOUNT,
        "result": "pressed",
        "after": "standby",
        "playing_device": "",
        "detail": "",
        "reported": False,
        "released": False,
        "dry_reads": False,
    }


@pytest.mark.parametrize(
    "stored",
    [
        pytest.param({"result": "pressed", "after": None}, id="pressed-without-its-read"),
        pytest.param({"result": "in-progress", "after": "standby"}, id="read-without-a-press"),
        pytest.param({"result": "pressed", "after": "playing"}, id="awake-not-woke"),
        pytest.param({"result": "woke", "after": "standby"}, id="woke-not-awake"),
        pytest.param({"result": "pressed", "after": "standby", "playing_device": "F0F000000009"}, id="device-no-zone"),
        pytest.param({"result": "pushed", "after": "standby"}, id="unknown-result"),
        pytest.param({"result": "pressed", "after": "standby", "released": True}, id="released-without-a-hold"),
        pytest.param({"result": "pressed", "after": "standby", "dry_reads": True}, id="dry-run-press"),
    ],
)
def test_a_wedge_record_the_watchdog_never_writes_is_corrupt(tmp_path: Path, stored: dict[str, Any]) -> None:
    store = _store(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=_repairs(**{TARGET: PRESSED})))
    document = pydantic_core.from_json(store.path.read_bytes())
    document["account_repairs"]["wedges"][TARGET].update(stored)
    store.path.write_bytes(pydantic_core.to_json(document))
    with store.lock():
        try:
            loaded = store.load()
        except ValueError as exc:
            pytest.fail(f"the load failed instead of setting the file aside: {exc}")
    assert loaded.corrupt_notice is not None
    assert loaded.account_repairs.wedges == {}
