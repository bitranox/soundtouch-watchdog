"""The account as last seen whole: which speakers belong to it and when it last changed (M3 G18e, G19c).

``observe_accounts`` runs on every pass before a repair is chosen; these tests drive it directly
with hand-built readings of one account whose stored copy lost button 3. A pass that reads only
part of the account still drops the time of a slot it saw healthy and restarts the quiet period
for a speaker it saw changed, so a stale view never lets a later deliberate delete pass.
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
    orion_preset,
    orion_rows,
    slot_times,
    speaker_reading,
    with_slot_times,
)
from soundtouch_watchdog.domain.account_repair import AccountRepairs
from soundtouch_watchdog.domain.account_view import (
    RepairInputs,
    account_devices,
    account_of,
    merged_view,
    observe_accounts,
)
from soundtouch_watchdog.domain.ahead_note import NotedTime
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.readings import (
    DeviceRef,
    Preset,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerReading,
)
from soundtouch_watchdog.domain.repair_types import AccountView, SpeakerView
from soundtouch_watchdog.domain.watch import Baseline, WatchState

OTHER_ACCOUNT = "1000002"
STRANGER = DeviceRef(ip="192.0.2.13", device_id="F0F000000003", name="Speaker 3")


def _reading(
    device: DeviceRef, *, presets: tuple[Preset, ...] = SIX, missing: tuple[int, ...] = (3,)
) -> SpeakerReading:
    return speaker_reading(device, presets=presets, rows=orion_rows(*missing))


def _short(device: DeviceRef) -> Finding:
    return Finding(
        FindingKind.ACCOUNT_SHORT, device.device_id, device.name, "button(s) 3 missing in the service's copy"
    )


WATCH = WatchState(
    keys={},
    baselines={
        d.device_id: Baseline(device=d, account=ACCOUNT, presets=SIX, taken_at=NOW - 3600) for d in (TARGET, PEER)
    },
    last_seen={},
)


def _inputs(
    *readings: SpeakerReading, repairs: AccountRepairs | None = None, faulty: bool = True, now: int = NOW
) -> RepairInputs:
    return RepairInputs(
        findings=(_short(TARGET), _short(PEER)) if faulty else (),
        site=SiteReading(ServiceReading(ServiceStatus.UP), speakers=readings),
        watch=WATCH,
        repairs=repairs if repairs is not None else AccountRepairs.empty(),
        now=now,
    )


def _with_view(view: AccountView) -> AccountRepairs:
    return AccountRepairs(records={}, views={ACCOUNT: view})


BOTH = (_reading(TARGET), _reading(PEER))
#: The view a first pass over BOTH takes, ten minutes before NOW.
OLD = observe_accounts(_inputs(*BOTH, now=NOW - 600)).views[ACCOUNT]


# --- who belongs to the account (G19c) --------------------------------------------------------


def test_a_silent_peer_is_a_member_by_its_last_known_good() -> None:
    silent = SpeakerReading(PEER, reachable=False, error="timed out")
    stranger = Baseline(device=STRANGER, account=OTHER_ACCOUNT, presets=SIX, taken_at=NOW - 3600)
    watch = replace(WATCH, baselines={**WATCH.baselines, STRANGER.device_id: stranger})
    site = SiteReading(ServiceReading(ServiceStatus.UP), speakers=(_reading(TARGET), silent))
    assert account_devices(ACCOUNT, site, watch) == (TARGET, PEER)
    assert account_of(PEER.device_id, site, watch) == ACCOUNT


# --- the view and its quiet clock (G18e) -------------------------------------------------------


def test_no_view_is_taken_now_with_every_faulty_slot_since_now() -> None:
    view = observe_accounts(_inputs(*BOTH)).views[ACCOUNT]
    assert view.quiet_since == NOW
    assert slot_times(view) == {TARGET.device_id: {3: NOW}, PEER.device_id: {3: NOW}}
    assert {d: s.presets for d, s in view.speakers.items()} == {TARGET.device_id: SIX, PEER.device_id: SIX}


def test_an_unchanged_account_keeps_the_time_of_its_last_change() -> None:
    view = observe_accounts(_inputs(*BOTH, repairs=_with_view(OLD))).views[ACCOUNT]
    assert view.quiet_since == NOW - 600


def test_the_same_station_respelt_is_no_change() -> None:
    absolute = tuple(orion_preset(slot, stream, service=SERVICE) for slot, stream in enumerate(STREAMS, start=1))
    assert absolute[0].location != SIX[0].location
    view = observe_accounts(_inputs(_reading(TARGET, presets=absolute), _reading(PEER), repairs=_with_view(OLD)))
    assert view.views[ACCOUNT].quiet_since == NOW - 600


def test_a_changed_speaker_restarts_the_quiet_period() -> None:
    changed = tuple(orion_preset(5, "https://other.example.com/live") if p.slot == 5 else p for p in SIX)
    view = observe_accounts(_inputs(_reading(TARGET), _reading(PEER, presets=changed), repairs=_with_view(OLD)))
    assert view.views[ACCOUNT].quiet_since == NOW


def test_an_account_read_whole_without_the_fault_loses_its_view() -> None:
    clean = (_reading(TARGET, missing=()), _reading(PEER, missing=()))
    assert observe_accounts(_inputs(*clean, repairs=_with_view(OLD), faulty=False)).views == {}


SILENT_PEER = SpeakerReading(PEER, reachable=False, error="timed out")


def test_an_account_not_read_whole_and_unchanged_where_read_keeps_its_view() -> None:
    repairs = observe_accounts(_inputs(_reading(TARGET), SILENT_PEER, repairs=_with_view(OLD)))
    assert repairs.views[ACCOUNT] == OLD


def test_a_part_read_that_saw_a_speaker_change_restarts_the_quiet_period() -> None:
    # The view's speakers stay as last seen whole; only its clock moves.
    changed = tuple(p for p in SIX if p.slot != 5)
    repairs = observe_accounts(_inputs(_reading(TARGET, presets=changed), SILENT_PEER, repairs=_with_view(OLD)))
    assert repairs.views[ACCOUNT] == replace(OLD, since=NotedTime(NOW))


def test_a_slot_seen_healthy_on_a_part_read_loses_its_time_on_every_speaker() -> None:
    # The owner restored button 3, the peer did not answer. Kept, the old time would let the
    # button's next loss (a deliberate delete reaching the account's copy first) pass its hold;
    # the copy is one per account, so the silent peer's time for it goes too. Slot 5, still
    # missing from the copy, keeps its time.
    old = with_slot_times(OLD, {TARGET.device_id: {3: NOW - 900}, PEER.device_id: {3: NOW - 900, 5: NOW - 900}})
    healed = _reading(TARGET, missing=(5,))
    view = observe_accounts(_inputs(healed, SILENT_PEER, repairs=_with_view(old), faulty=False)).views[ACCOUNT]
    assert slot_times(view) == {PEER.device_id: {5: NOW - 900}}
    assert view.quiet_since == NOW


def test_a_view_of_an_account_with_no_speaker_left_is_dropped() -> None:
    # No last-known-good and no reading names the account any more: nothing can be repaired there.
    repairs = AccountRepairs(records={}, views={ACCOUNT: OLD, OTHER_ACCOUNT: OLD})
    assert set(observe_accounts(_inputs(*BOTH, repairs=repairs)).views) == {ACCOUNT}


def test_a_speaker_gone_from_the_account_restarts_the_quiet_period() -> None:
    stranger = SpeakerView(presets=SIX, stored=(), slot_since={})
    view = replace(OLD, speakers={**OLD.speakers, STRANGER.device_id: stranger})
    assert observe_accounts(_inputs(*BOTH, repairs=_with_view(view))).views[ACCOUNT].quiet_since == NOW


def test_a_part_read_of_a_speaker_the_view_lacks_restarts_the_quiet_period() -> None:
    view = replace(OLD, speakers={PEER.device_id: OLD.speakers[PEER.device_id]})
    repairs = observe_accounts(_inputs(_reading(TARGET), SILENT_PEER, repairs=_with_view(view)))
    assert repairs.views[ACCOUNT].quiet_since == NOW


def test_an_account_not_read_whole_gets_no_view() -> None:
    assert observe_accounts(_inputs(_reading(TARGET), SILENT_PEER)).views == {}


def test_a_view_keeps_its_own_copy_of_what_it_was_given() -> None:
    slots = {3: NotedTime(NOW)}
    speakers = {TARGET.device_id: SpeakerView(presets=SIX, stored=orion_rows(3), slot_since=slots)}
    view = AccountView(NotedTime(NOW), speakers)
    speakers[PEER.device_id] = SpeakerView(presets=SIX, stored=orion_rows(3), slot_since={})
    slots[4] = NotedTime(NOW)
    assert list(view.speakers) == [TARGET.device_id]
    assert view.speakers[TARGET.device_id].stored == orion_rows(3)
    assert slot_times(view) == {TARGET.device_id: {3: NOW}}


def test_slot_times_are_kept_apart_from_the_quiet_clock() -> None:
    # Slot 3 still faulty across the change keeps its time, slot 5 newly faulty gets now, and
    # slot 4, filled again, is dropped.
    old = with_slot_times(OLD, {TARGET.device_id: {3: NOW - 900, 4: NOW - 900}})
    readings = (_reading(TARGET, missing=(3, 5)), _reading(PEER, missing=(3, 5)))
    view = observe_accounts(_inputs(*readings, repairs=_with_view(old))).views[ACCOUNT]
    assert view.quiet_since == NOW
    assert view.slot_since(TARGET.device_id) == {3: NOW - 900, 5: NOW}


def test_a_speaker_the_view_does_not_hold_has_no_slot_times() -> None:
    # A speaker that joined the account since it was last read whole: none of its slots has
    # waited a hold yet, whatever its peers' slots have.
    view = with_slot_times(OLD, {TARGET.device_id: {3: NOW - 900}})
    assert view.slot_since(STRANGER.device_id) == {}


def test_a_pass_counts_every_time_ahead_of_the_clock_from_now() -> None:
    # The view's slot time and its own time, taken while the clock ran ahead, would hold the
    # slot and the quiet period for the length of the skew. Both are kept: the clock may be behind.
    ahead = NOW + 7200
    view = with_slot_times(
        replace(OLD, since=NotedTime(ahead)), {TARGET.device_id: {3: ahead}, PEER.device_id: {3: NOW - 900}}
    )
    after = observe_accounts(_inputs(*BOTH, repairs=_with_view(view))).views[ACCOUNT]
    assert (after.since.own, after.quiet_since) == (ahead, NOW)
    assert after.slot_since(TARGET.device_id) == {3: NOW}
    assert slot_times(after) == {TARGET.device_id: {3: ahead}, PEER.device_id: {3: NOW - 900}}


def _passes(view: AccountView, *clocks: int, readings: tuple[SpeakerReading, ...] = BOTH) -> AccountView:
    for now in clocks:
        view = observe_accounts(_inputs(*readings, repairs=_with_view(view), now=now)).views[ACCOUNT]
    return view


def test_times_the_clock_was_behind_count_from_themselves_again() -> None:
    view = _passes(OLD, NOW - 7200, NOW)
    assert view.since == NotedTime(OLD.quiet_since)
    assert slot_times(view) == slot_times(OLD)


def test_times_the_clock_walked_up_to_start_no_second_wait() -> None:
    # Seen ahead at the first pass and 900 s later still; the clock then passes them.
    first = OLD.quiet_since - 1000
    view = _passes(OLD, first, first + 900, first + 1100)
    assert view.since == NotedTime(first + 200)
    assert slot_times(view) == {TARGET.device_id: {3: first + 200}, PEER.device_id: {3: first + 200}}


def test_a_slot_lost_while_the_clock_is_behind_waits_from_its_own_pass() -> None:
    # Its time is the reading of the clock that was behind; the view's, not reached yet, has its own note.
    first = OLD.quiet_since - 7200
    both = (_reading(TARGET, missing=(3, 5)), _reading(PEER, missing=(3, 5)))
    view = _passes(_passes(OLD, first), first + 600, first + 1200, readings=both)
    assert view.slot_since(TARGET.device_id) == {3: first, 5: first + 600}
    # Right again: button 3 has waited since its own time, button 5 since its own pass.
    assert _passes(view, OLD.quiet_since + 3600, readings=both).slot_since(TARGET.device_id) == {
        3: OLD.quiet_since,
        5: first + 600,
    }


def _lost(*slots: int) -> tuple[SpeakerReading, SpeakerReading]:
    return _reading(TARGET, missing=slots), _reading(PEER, missing=slots)


@pytest.mark.parametrize("back_by", [0, 40, 3000], ids=["right", "back a little", "back far"])
def test_a_time_taken_beside_one_dated_ahead_never_counts_from_before_its_own_pass(back_by: int) -> None:
    # The clock ran ahead when OLD was taken and was corrected. Button 5 goes 3600 s later, which
    # restarts the quiet period too; the clock then steps back below that pass, and is right again.
    first = OLD.quiet_since - 36_000
    lost_at = first + 3600
    view = _passes(_passes(OLD, first), lost_at, readings=_lost(3, 5))
    view = _passes(view, lost_at - back_by, lost_at + 60, readings=_lost(3, 5))
    assert view.quiet_since == lost_at
    # Button 3's own count moves only with a clock that falls back further than its first look.
    assert view.slot_since(TARGET.device_id) == {3: first, 5: lost_at}


def test_a_part_read_that_restarts_the_quiet_period_starts_it_without_the_old_note() -> None:
    first = OLD.quiet_since - 36_000
    changed = tuple(orion_preset(5, "https://other.example.com/live") if p.slot == 5 else p for p in SIX)
    seen_at = first + 3600
    readings = (_reading(TARGET, presets=changed), SILENT_PEER)
    view = _passes(_passes(OLD, first), seen_at, readings=readings)
    assert view.noted(now=seen_at - 40).noted(now=seen_at + 60).quiet_since == seen_at


def test_a_view_read_in_part_keeps_the_note() -> None:
    # The peer is silent on the second pass; the third, whole again, still counts from the first.
    first = OLD.quiet_since - 7200
    view = _passes(_passes(OLD, first), first + 600, readings=(_reading(TARGET), SILENT_PEER))
    assert view.quiet_since == first
    assert _passes(view, first + 1200).quiet_since == first


# --- two takes of one account ---------------------------------------------------------------------


@pytest.mark.parametrize("noted_first", [True, False], ids=["read-first", "stored-first"])
def test_a_take_s_note_never_ages_a_time_the_other_take_took_later(noted_first: bool) -> None:
    # One take saw the button's time ahead for an hour, by a clock that reads right again by now;
    # the other holds a later time of its own, taken since.
    noted = with_slot_times(OLD, {TARGET.device_id: {3: NOW - 200}}).noted(now=NOW - 4000).noted(now=NOW - 400)
    fresh = with_slot_times(OLD, {TARGET.device_id: {3: NOW - 60}})
    seen, stored = (noted, fresh) if noted_first else (fresh, noted)
    assert merged_view(seen, stored, now=NOW).slot_since(TARGET.device_id) == {3: NOW - 60}


def test_a_button_lost_beside_one_dated_ahead_is_not_aged_where_two_takes_are_compared() -> None:
    # The read without the lock saw button 5 newly gone; the clock steps back while the command waits.
    first = OLD.quiet_since - 36_000
    before = _passes(OLD, first)
    seen_at = first + 3600
    seen = _passes(before, seen_at, readings=_lost(3, 5))
    for one, other in ((seen, before), (seen, seen), (seen, None), (before, seen)):
        merged = merged_view(one, other, now=seen_at - 40)
        assert merged.quiet_since == seen_at - 40
        assert merged.slot_since(TARGET.device_id) == {3: first, 5: seen_at - 40}


def test_a_pass_that_saw_the_account_change_outlasts_a_first_read_dated_ahead() -> None:
    # The first read's times lie ahead and have long been waited for. A pass at the right time then
    # saw every button healthy and button 3 lost again: its times are the later ones, whatever they read.
    first = OLD.quiet_since - 36_000
    seen = _passes(OLD, first, first + 3600)
    stored = _passes(_passes(seen, first + 3660, readings=_lost()), first + 3720)
    merged = merged_view(seen, stored, now=first + 3780)
    assert merged.quiet_since == first + 3720
    assert merged.slot_since(TARGET.device_id) == {3: first + 3720}


def test_a_button_a_pass_saw_held_during_the_wait_stays_dropped_beside_an_unchanged_quiet_time() -> None:
    # A pass that read one speaker saw button 3 held: the account did not change, so both takes hold
    # one quiet time, noted later by the first read. The pass's take still says which buttons wait.
    seen = OLD.noted(now=OLD.quiet_since - 3000)
    stored = with_slot_times(OLD.noted(now=OLD.quiet_since - 4000), {})
    merged = merged_view(seen, stored, now=OLD.quiet_since - 2000)
    assert merged.quiet_since == OLD.quiet_since - 3000
    assert slot_times(merged) == {}


def test_two_takes_dated_ahead_wait_from_the_later_note() -> None:
    early, late = OLD.noted(now=OLD.quiet_since - 4000), OLD.noted(now=OLD.quiet_since - 3000)
    for seen, stored in ((early, late), (late, early)):
        assert merged_view(seen, stored, now=OLD.quiet_since - 2000).quiet_since == OLD.quiet_since - 3000
