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
    assert view.at == NOW
    assert slot_times(view) == {TARGET.device_id: {3: NOW}, PEER.device_id: {3: NOW}}
    assert {d: s.presets for d, s in view.speakers.items()} == {TARGET.device_id: SIX, PEER.device_id: SIX}


def test_an_unchanged_account_keeps_the_time_of_its_last_change() -> None:
    view = observe_accounts(_inputs(*BOTH, repairs=_with_view(OLD))).views[ACCOUNT]
    assert view.at == NOW - 600


def test_the_same_station_respelt_is_no_change() -> None:
    absolute = tuple(orion_preset(slot, stream, service=SERVICE) for slot, stream in enumerate(STREAMS, start=1))
    assert absolute[0].location != SIX[0].location
    view = observe_accounts(_inputs(_reading(TARGET, presets=absolute), _reading(PEER), repairs=_with_view(OLD)))
    assert view.views[ACCOUNT].at == NOW - 600


def test_a_changed_speaker_restarts_the_quiet_period() -> None:
    changed = tuple(orion_preset(5, "https://other.example.com/live") if p.slot == 5 else p for p in SIX)
    view = observe_accounts(_inputs(_reading(TARGET), _reading(PEER, presets=changed), repairs=_with_view(OLD)))
    assert view.views[ACCOUNT].at == NOW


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
    assert repairs.views[ACCOUNT] == replace(OLD, at=NOW)


def test_a_slot_seen_healthy_on_a_part_read_loses_its_time_on_every_speaker() -> None:
    # The owner restored button 3, the peer did not answer. Kept, the old time would let the
    # button's next loss (a deliberate delete reaching the account's copy first) pass its hold;
    # the copy is one per account, so the silent peer's time for it goes too. Slot 5, still
    # missing from the copy, keeps its time.
    old = with_slot_times(OLD, {TARGET.device_id: {3: NOW - 900}, PEER.device_id: {3: NOW - 900, 5: NOW - 900}})
    healed = _reading(TARGET, missing=(5,))
    view = observe_accounts(_inputs(healed, SILENT_PEER, repairs=_with_view(old), faulty=False)).views[ACCOUNT]
    assert slot_times(view) == {PEER.device_id: {5: NOW - 900}}
    assert view.at == NOW


def test_a_view_of_an_account_with_no_speaker_left_is_dropped() -> None:
    # No last-known-good and no reading names the account any more: nothing can be repaired there.
    repairs = AccountRepairs(records={}, views={ACCOUNT: OLD, OTHER_ACCOUNT: OLD})
    assert set(observe_accounts(_inputs(*BOTH, repairs=repairs)).views) == {ACCOUNT}


def test_a_speaker_gone_from_the_account_restarts_the_quiet_period() -> None:
    stranger = SpeakerView(presets=SIX, stored=(), slot_since={})
    view = replace(OLD, speakers={**OLD.speakers, STRANGER.device_id: stranger})
    assert observe_accounts(_inputs(*BOTH, repairs=_with_view(view))).views[ACCOUNT].at == NOW


def test_a_part_read_of_a_speaker_the_view_lacks_restarts_the_quiet_period() -> None:
    view = replace(OLD, speakers={PEER.device_id: OLD.speakers[PEER.device_id]})
    repairs = observe_accounts(_inputs(_reading(TARGET), SILENT_PEER, repairs=_with_view(view)))
    assert repairs.views[ACCOUNT].at == NOW


def test_an_account_not_read_whole_gets_no_view() -> None:
    assert observe_accounts(_inputs(_reading(TARGET), SILENT_PEER)).views == {}


def test_a_view_keeps_its_own_copy_of_what_it_was_given() -> None:
    slots = {3: NOW}
    speakers = {TARGET.device_id: SpeakerView(presets=SIX, stored=orion_rows(3), slot_since=slots)}
    view = AccountView(at=NOW, speakers=speakers)
    speakers[PEER.device_id] = SpeakerView(presets=SIX, stored=orion_rows(3), slot_since={})
    slots[4] = NOW
    assert list(view.speakers) == [TARGET.device_id]
    assert view.speakers[TARGET.device_id].stored == orion_rows(3)
    assert slot_times(view) == {TARGET.device_id: {3: NOW}}


def test_slot_times_are_kept_apart_from_the_quiet_clock() -> None:
    # Slot 3 still faulty across the change keeps its time, slot 5 newly faulty gets now, and
    # slot 4, filled again, is dropped.
    old = with_slot_times(OLD, {TARGET.device_id: {3: NOW - 900, 4: NOW - 900}})
    readings = (_reading(TARGET, missing=(3, 5)), _reading(PEER, missing=(3, 5)))
    view = observe_accounts(_inputs(*readings, repairs=_with_view(old))).views[ACCOUNT]
    assert view.at == NOW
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
    view = with_slot_times(replace(OLD, at=ahead), {TARGET.device_id: {3: ahead}, PEER.device_id: {3: NOW - 900}})
    after = observe_accounts(_inputs(*BOTH, repairs=_with_view(view))).views[ACCOUNT]
    assert (after.at, after.quiet_since) == (ahead, NOW)
    assert after.slot_since(TARGET.device_id) == {3: NOW}
    assert slot_times(after) == {TARGET.device_id: {3: ahead}, PEER.device_id: {3: NOW - 900}}


def _passes(view: AccountView, *clocks: int, readings: tuple[SpeakerReading, ...] = BOTH) -> AccountView:
    for now in clocks:
        view = observe_accounts(_inputs(*readings, repairs=_with_view(view), now=now)).views[ACCOUNT]
    return view


def test_times_the_clock_was_behind_count_from_themselves_again() -> None:
    view = _passes(OLD, NOW - 7200, NOW)
    assert (view.at, view.quiet_since, view.ahead) == (OLD.at, OLD.at, None)
    assert slot_times(view) == slot_times(OLD)


def test_times_the_clock_walked_up_to_start_no_second_wait() -> None:
    # Seen ahead at the first pass and 900 s later still; the clock then passes them.
    first = OLD.at - 1000
    view = _passes(OLD, first, first + 900, first + 1100)
    assert (view.quiet_since, view.ahead) == (first + 200, None)
    assert slot_times(view) == {TARGET.device_id: {3: first + 200}, PEER.device_id: {3: first + 200}}


def test_a_slot_lost_while_the_clock_is_behind_waits_from_its_own_pass() -> None:
    # Its time lies before the view's, which the clock has not reached: the note is not its.
    first = OLD.at - 7200
    both = (_reading(TARGET, missing=(3, 5)), _reading(PEER, missing=(3, 5)))
    view = _passes(_passes(OLD, first), first + 600, first + 1200, readings=both)
    assert view.slot_since(TARGET.device_id) == {3: first, 5: first + 600}
    # Right again: button 3 has waited since its own time, button 5 since its own pass.
    assert _passes(view, OLD.at + 3600, readings=both).slot_since(TARGET.device_id) == {3: OLD.at, 5: first + 600}


def test_a_view_read_in_part_keeps_the_note() -> None:
    # The peer is silent on the second pass; the third, whole again, still counts from the first.
    first = OLD.at - 7200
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


def test_two_takes_dated_ahead_wait_from_the_later_note() -> None:
    early, late = OLD.noted(now=OLD.at - 4000), OLD.noted(now=OLD.at - 3000)
    for seen, stored in ((early, late), (late, early)):
        assert merged_view(seen, stored, now=OLD.at - 2000).quiet_since == OLD.at - 3000
