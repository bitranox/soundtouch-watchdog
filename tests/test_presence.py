"""The record the short repair's restore from peers is anchored to: each speaker's presence (design 4.4).

Driven through ``observed_presence`` over readings built as a pass reads them, pass after pass, and
through the real file store for what the state file keeps. A wedged reading, an unread peer, a
speaker that did not answer and a gap between passes each get a test of their own.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pydantic_core
import pytest
from pydantic import BaseModel

from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    PEER,
    SIX,
    TARGET,
    speaker_reading,
)
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.state import StoredState
from soundtouch_watchdog.domain.account_repair import AccountRepairs
from soundtouch_watchdog.domain.presence import Presence, SlotHeld, observed_presence
from soundtouch_watchdog.domain.readings import DeviceRef, ServiceReading, ServiceStatus, SiteReading, SpeakerReading
from soundtouch_watchdog.domain.watch import Baseline, WatchState

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

PASS_S = 600
START = 1_790_000_000
THIRD = DeviceRef(ip="192.0.2.13", device_id="F0F000000003", name="Speaker 3")
WITHOUT_3 = tuple(p for p in SIX if p.slot != 3)


def _site(*readings: SpeakerReading) -> SiteReading:
    return SiteReading(ServiceReading(ServiceStatus.UP), speakers=readings)


def _watch(*, last_pass_at: int | None, devices: tuple[DeviceRef, ...] = (TARGET, PEER)) -> WatchState:
    baselines = {d.device_id: Baseline(device=d, account=ACCOUNT, presets=SIX, taken_at=START) for d in devices}
    return WatchState(keys={}, baselines=baselines, last_seen={}, last_pass_at=last_pass_at)


def _passes(*sites: SiteReading, devices: tuple[DeviceRef, ...] = (TARGET, PEER)) -> dict[str, Presence]:
    # One pass per site, PASS_S apart, each fed what the one before left.
    seen: Mapping[str, Presence] = {}
    for n, site in enumerate(sites):
        now = START + n * PASS_S
        last = None if n == 0 else now - PASS_S
        seen = observed_presence(seen, site, _watch(last_pass_at=last, devices=devices), now=now, site_pass_s=PASS_S)
    return dict(seen)


def _wedged(device: DeviceRef) -> SpeakerReading:
    return replace(speaker_reading(device), wedged=True)


def _gone(device: DeviceRef) -> SpeakerReading:
    return SpeakerReading(device=device, reachable=False)


BOTH = _site(speaker_reading(TARGET), speaker_reading(PEER))
LOST = _site(speaker_reading(TARGET, presets=WITHOUT_3), speaker_reading(PEER))


def test_every_answering_pass_holding_a_button_moves_its_pass_and_the_run_starts_once() -> None:
    seen = _passes(BOTH, BOTH, BOTH)[TARGET.device_id]
    assert seen.last_held == {slot: SlotHeld(START + 2 * PASS_S, True) for slot in range(1, 7)}
    assert seen.answering_since == START


def test_a_button_no_longer_held_keeps_the_last_pass_it_was_held_on() -> None:
    seen = _passes(BOTH, LOST, LOST)[TARGET.device_id]
    assert seen.last_held.get(3) == SlotHeld(START, True)
    assert seen.last_held[4] == SlotHeld(START + 2 * PASS_S, False)


def test_a_wedged_reading_moves_no_button_and_breaks_the_run() -> None:
    seen = _passes(BOTH, _site(_wedged(TARGET), speaker_reading(PEER)))[TARGET.device_id]
    assert seen.last_held[3] == SlotHeld(START, True)
    assert seen.answering_since is None


def test_one_pass_without_an_answer_breaks_the_run_and_the_next_answer_starts_a_new_one() -> None:
    sites = (BOTH, _site(speaker_reading(TARGET), _gone(PEER)), BOTH)
    assert _passes(*sites)[PEER.device_id].answering_since == START + 2 * PASS_S
    assert _passes(*sites[:2])[PEER.device_id].answering_since is None


@pytest.mark.parametrize(
    ("peer", "matched"),
    [
        pytest.param(speaker_reading(PEER), True, id="same-set"),
        pytest.param(_gone(PEER), False, id="peer-unread"),
        pytest.param(_wedged(PEER), False, id="peer-wedged"),
        pytest.param(speaker_reading(PEER, presets=WITHOUT_3), False, id="peer-set-differs"),
        pytest.param(speaker_reading(PEER, presets=(*WITHOUT_3, replace(SIX[2], name="Other"))), False, id="station"),
    ],
)
def test_a_pass_matches_only_when_every_peer_answered_with_the_same_set(peer: SpeakerReading, matched: bool) -> None:
    seen = _passes(_site(speaker_reading(TARGET), peer))[TARGET.device_id]
    assert seen.last_held[3].matched is matched


def test_a_peer_known_only_by_its_last_known_good_must_answer_too() -> None:
    seen = _passes(BOTH, devices=(TARGET, PEER, THIRD))
    assert seen[TARGET.device_id].last_held[3].matched is False
    assert seen[THIRD.device_id] == Presence({}, None)


def test_a_speaker_with_no_account_matches_nobody() -> None:
    lone = speaker_reading(TARGET, account="")
    assert _passes(_site(lone, speaker_reading(PEER)))[TARGET.device_id].last_held[3].matched is False


def test_a_gap_between_passes_restarts_every_run() -> None:
    first = observed_presence({}, BOTH, _watch(last_pass_at=None), now=START, site_pass_s=PASS_S)
    later = START + 2 * PASS_S + 1
    after = observed_presence(first, BOTH, _watch(last_pass_at=START), now=later, site_pass_s=PASS_S)
    assert {seen.answering_since for seen in after.values()} == {later}
    within = observed_presence(first, BOTH, _watch(last_pass_at=START), now=later - 1, site_pass_s=PASS_S)
    assert {seen.answering_since for seen in within.values()} == {START}


def test_a_speaker_neither_read_nor_known_is_dropped() -> None:
    gone = {"F0F0000000FF": Presence({1: SlotHeld(START, True)}, START)}
    assert "F0F0000000FF" not in observed_presence(gone, BOTH, _watch(last_pass_at=None), now=START, site_pass_s=PASS_S)


def test_a_clock_stepped_back_behind_any_presence_time_forgets_every_presence() -> None:
    # The peer's record holds nothing ahead; the target's does, so neither is kept.
    behind = Presence({3: SlotHeld(START - 600, True)}, START - 1200)
    ahead = {TARGET.device_id: Presence({3: SlotHeld(START + 900, True)}, START - 1200), PEER.device_id: behind}
    repairs = AccountRepairs(records={}, views={}, presence=ahead)
    assert repairs.with_future_times_reset(now=START).presence == {}
    assert repairs.with_future_times_reset(now=START + 900).presence == ahead


def test_a_run_started_ahead_of_the_clock_is_forgotten_too() -> None:
    ahead = {PEER.device_id: Presence({}, START + 1)}
    assert AccountRepairs(records={}, views={}, presence=ahead).with_future_times_reset(now=START).presence == {}


def test_a_pass_after_the_clock_stepped_back_starts_every_speaker_again() -> None:
    # The lost button 3 is forgotten with the rest; what each speaker holds now is stamped now.
    prior = {d.device_id: Presence({3: SlotHeld(START + 900, True)}, START - 1200) for d in (TARGET, PEER)}
    seen = observed_presence(prior, LOST, _watch(last_pass_at=START + 900), now=START, site_pass_s=PASS_S)
    assert seen[TARGET.device_id] == Presence({p.slot: SlotHeld(START, False) for p in WITHOUT_3}, START)
    assert seen[PEER.device_id] == Presence({p.slot: SlotHeld(START, False) for p in SIX}, START)


# --- the state file --------------------------------------------------------------------------------


def _store(tmp_path: Path) -> FileStateStore:
    store = FileStateStore(tmp_path / "state.json", clock=FixedClock(START), create=True)
    with store.lock():
        store.load()
    return store


SEEN = {TARGET.device_id: Presence({3: SlotHeld(START, True), 1: SlotHeld(START - 600, False)}, START - 600)}


def test_a_presence_survives_a_reload(tmp_path: Path) -> None:
    repairs = AccountRepairs(records={}, views={}, presence=SEEN)
    store = _store(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=repairs))
    with store.lock():
        assert store.load().account_repairs == repairs
    saved = pydantic_core.from_json(store.path.read_bytes())["account_repairs"]["presence"][TARGET.device_id]
    assert saved == {
        "last_held": [{"slot": 1, "at": START - 600, "matched": False}, {"slot": 3, "at": START, "matched": True}],
        "answering_since": START - 600,
    }


class _PreviousAccountRepairs(BaseModel, extra="forbid"):
    """The account repairs as the build before the short repair reads them: no ``presence`` key."""

    records: dict[str, Any] = {}
    views: dict[str, Any] = {}
    latch: dict[str, Any] | None = None
    wedges: dict[str, Any] = {}


def test_account_repairs_without_a_presence_save_what_the_previous_build_reads(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=AccountRepairs.replaced(at=START)))
    saved = pydantic_core.from_json(store.path.read_bytes())["account_repairs"]
    assert "presence" not in saved
    _PreviousAccountRepairs.model_validate(saved)


def test_a_button_held_twice_is_corrupt(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=AccountRepairs(records={}, views={}, presence=SEEN)))
    document = pydantic_core.from_json(store.path.read_bytes())
    held = document["account_repairs"]["presence"][TARGET.device_id]["last_held"]
    held.append(dict(held[0]))
    store.path.write_bytes(pydantic_core.to_json(document))
    with store.lock():
        loaded = store.load()
    assert loaded.corrupt_notice is not None
    assert loaded.account_repairs.presence == {}
