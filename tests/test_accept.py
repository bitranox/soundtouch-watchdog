"""``accept`` end to end: the real adapters, the in-process site and the real state file.

``serve``'s passes build the state here exactly as they do in production (``run_pass`` with the
M1 ``FakeSite``, a fixed clock per pass, the file store in ``tmp_path``); ``accept`` then runs
through ``run_accept`` against a store that may not create the file, as the command's does. The
deadline's timers are recorded and never fire by themselves, and its exit function fails the test.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from conftest import try_lock_from_another_thread
from lxml import etree

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    StateSettings,
    WatchdogSettings,
    pass_budget,
    pass_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import RecordingTimers, refuse_exit
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock
from soundtouch_watchdog.adapters.memory.state import HeldElsewhere
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.accept import AcceptConfig, AcceptOutcome, AcceptRequest, run_accept
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, run_pass
from soundtouch_watchdog.domain.baseline import Incomplete
from soundtouch_watchdog.domain.errors import (
    StateFileCorruptError,
    StateFileMissingError,
    StateLockBusyError,
    StateLockWaitStoppedError,
)
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.policy import record_delivery
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.digest import Message

K = FindingKind
NOW = 1_790_519_120
STEP = 600
ONE = "F0F000000003"
TWO = "F0F00000000D"
FIXTURES = Path(__file__).parent / "fixtures"


def _settings(tmp_path: Path) -> WatchdogSettings:
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        # The fixtures' clocks are one captured instant, and these passes span hours.
        clock_tolerance_s=30 * 86_400,
        alerts=AlertSettings(site="home", confirm_hold_s=0),
        state=StateSettings(directory=str(tmp_path / "state")),
    )


def _serve_store(settings: WatchdogSettings) -> StateStore:
    return state_store_opener(clock=FixedClock(NOW))(settings, create=True)


def _accept_store(settings: WatchdogSettings) -> StateStore:
    return state_store_opener(clock=FixedClock(NOW))(settings, create=False)


def _pass(site: FakeSite, settings: WatchdogSettings, *, at: int) -> PassOutcome:
    opener = site_opener(transport=site.transport(), clock=FixedClock(at))
    with opener(settings) as access:
        return run_pass(
            access, _serve_store(settings), kind=PassKind.SITE, config=pass_config(settings, notifiers=("email",))
        )


def _message(outcome: PassOutcome) -> Message | None:
    return outcome.routed["email"].message


def _deliver_everything(settings: WatchdogSettings, outcome: PassOutcome) -> None:
    """What the serve loop does after a pass: the delivery recorded over the state as loaded."""
    store = _serve_store(settings)
    with store.lock():
        state = store.load()
        folded = outcome.folded
        keys = record_delivery(
            state.watch.keys, folded, alerts=folded.alerts, recoveries=folded.recoveries, now=outcome.now
        )
        state = replace(state, watch=replace(state.watch, keys=keys))
        if outcome.first_pass_summary_since is not None:
            state = state.first_pass_summary_delivered(due_since=outcome.first_pass_summary_since)
        store.save(state)


def _config(
    settings: WatchdogSettings, *, timers: RecordingTimers | None = None, lock_wait_s: float = 5
) -> AcceptConfig:
    return AcceptConfig(
        max_parallel=settings.timeouts.max_parallel,
        clock_tolerance_s=settings.clock_tolerance_s,
        budget=pass_budget(settings),
        lock_wait_s=lock_wait_s,
        deadline=ProcessDeadline(timers=timers if timers is not None else RecordingTimers(), exit_process=refuse_exit),
    )


def _accept(
    site: FakeSite,
    settings: WatchdogSettings,
    *,
    at: int,
    request: AcceptRequest | None = None,
    store: StateStore | None = None,
    config: AcceptConfig | None = None,
) -> AcceptOutcome:
    opener = site_opener(transport=site.transport(), clock=FixedClock(at))
    with opener(settings) as access:
        return run_accept(
            access,
            store if store is not None else _accept_store(settings),
            config=config if config is not None else _config(settings),
            request=request if request is not None else AcceptRequest(),
        )


def _state(settings: WatchdogSettings) -> StoredState:
    store = _accept_store(settings)
    with store.lock():
        return store.load()


def _without_presets(body: bytes, ids: set[str]) -> bytes:
    root = etree.fromstring(body)
    for preset in root.findall("preset"):
        if preset.get("id") in ids:
            root.remove(preset)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def _without_rows(body: bytes, slots: set[int]) -> bytes:
    document = json.loads(body)
    document["data"]["rows"] = [row for row in document["data"]["rows"] if row["slot"] not in slots]
    return json.dumps(document).encode()


def _slots(outcome: AcceptOutcome, device_id: str) -> tuple[tuple[int, ...] | None, tuple[int, ...]]:
    (taken,) = [a for a in outcome.acceptance.accepted if a.device_id == device_id]
    before = None if taken.before is None else tuple(p.slot for p in taken.before.presets)
    return before, tuple(p.slot for p in taken.after.presets)


def _button_two_removed_in_the_player(site: FakeSite) -> None:
    # A deliberate change: the owner deleted button 2 in the player, so the speaker AND the
    # service's copy lost it. Only the last-known-good still remembers it.
    speaker = site.speakers["192.0.2.11"]
    speaker.presets = _without_presets(speaker.presets, {"2"})
    site.stored["192.0.2.11"] = _without_rows(site.stored["192.0.2.11"], {2})


# --- what accept takes -------------------------------------------------------------------------


def test_a_deliberate_preset_change_is_accepted_and_its_alert_cleared_without_a_recovery(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _button_two_removed_in_the_player(home_site)
    short = AlertKey(K.SHORT, ONE)
    alerted = _pass(home_site, settings, at=NOW + STEP)
    assert alerted.folded.alerts == (short,)
    _deliver_everything(settings, alerted)
    assert _state(settings).watch.keys[short].alerted

    outcome = _accept(home_site, settings, at=NOW + 2 * STEP)
    assert outcome.saved
    assert outcome.acceptance.cleared == (short,)
    assert _slots(outcome, ONE) == ((1, 2, 3, 4, 5, 6), (1, 3, 4, 5, 6))
    saved = _state(settings).watch
    assert short not in saved.keys
    assert [p.slot for p in saved.baselines[ONE].presets] == [1, 3, 4, 5, 6]
    assert saved.baselines[ONE].taken_at == NOW + 2 * STEP

    # The owner's own output was the acknowledgement: the next pass owes no recovery, says nothing.
    after = _pass(home_site, settings, at=NOW + 3 * STEP)
    assert (after.folded.alerts, after.folded.recoveries) == ((), ())
    assert _message(after) is None
    assert short not in after.folded.keys


def test_a_speaker_listed_by_its_address_is_accepted_under_its_own_id(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.list_devices({"192.0.2.11": {"info": {"device_id": ONE, "name": "Speaker 1"}}, "192.0.2.12": {}})
    outcome = _accept(home_site, settings, at=NOW + STEP)
    assert {a.device_id for a in outcome.acceptance.accepted} == {ONE, TWO}
    assert set(_state(settings).watch.baselines) == {ONE, TWO}
    assert "192.0.2.12" not in _state(settings).watch.baselines


def _unplugged(site: FakeSite) -> None:
    site.speakers["192.0.2.12"].reachable = False


def _radio_not_ready(site: FakeSite) -> None:
    site.speakers["192.0.2.12"].sources = (FIXTURES / "speaker" / "sources_radio_unavailable.xml").read_bytes()


@pytest.mark.parametrize(
    ("break_it", "reason"),
    [(_unplugged, Incomplete.DID_NOT_ANSWER), (_radio_not_ready, Incomplete.RADIO_NOT_READY)],
    ids=["unreachable", "radio-not-ready"],
)
def test_a_speaker_whose_reading_is_not_complete_keeps_its_last_known_good_and_is_named(
    home_site: FakeSite, tmp_path: Path, break_it: Callable[[FakeSite], None], reason: Incomplete
) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    before = _state(settings).watch.baselines[TWO]
    break_it(home_site)

    outcome = _accept(home_site, settings, at=NOW + STEP)
    assert outcome.saved
    assert [(n.device.device_id, n.reason) for n in outcome.acceptance.not_accepted] == [(TWO, reason)]
    assert [a.device_id for a in outcome.acceptance.accepted] == [ONE]
    assert _state(settings).watch.baselines[TWO] == before


def test_findings_that_are_not_differences_against_last_known_good_survive_an_accept(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.speakers["192.0.2.12"].reachable = False
    home_site.stored["192.0.2.11"] = (FIXTURES / "service" / "stored_one_slot_differs.json").read_bytes()
    _pass(home_site, settings, at=NOW + STEP)
    before = _state(settings).watch.keys
    unreachable, disagrees = AlertKey(K.UNREACHABLE, TWO), AlertKey(K.DISAGREES, ONE)
    assert {unreachable, disagrees} <= set(before)

    outcome = _accept(home_site, settings, at=NOW + 2 * STEP)
    # Speaker 1 was complete, so its reading was taken; its disagreement with the service is not
    # a difference against last-known-good, so accept does not settle it.
    assert [a.device_id for a in outcome.acceptance.accepted] == [ONE]
    assert outcome.acceptance.cleared == ()
    after = _state(settings).watch.keys
    assert (after[unreachable], after[disagrees]) == (before[unreachable], before[disagrees])


def test_a_speaker_taken_while_its_disagrees_is_alerting_keeps_the_key_and_promotes_its_presets(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.stored["192.0.2.11"] = (FIXTURES / "service" / "stored_one_slot_differs.json").read_bytes()
    disagrees = AlertKey(K.DISAGREES, ONE)
    _pass(home_site, settings, at=NOW + STEP)
    alerted = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert disagrees in alerted.folded.alerts
    _deliver_everything(settings, alerted)
    before = _state(settings).watch.keys[disagrees]
    assert before.alerted

    _button_two_removed_in_the_player(home_site)
    outcome = _accept(home_site, settings, at=NOW + 3 * STEP)
    # The deliberate change is a difference against last-known-good and is taken; the
    # disagreement is not, so it is neither cleared nor kept: it stands exactly as recorded.
    assert outcome.saved
    assert ONE in {a.device_id for a in outcome.acceptance.accepted}
    assert _slots(outcome, ONE) == ((1, 2, 3, 4, 5, 6), (1, 3, 4, 5, 6))
    assert outcome.acceptance.cleared == ()
    assert outcome.acceptance.kept == ()
    assert _state(settings).watch.keys[disagrees] == before


# --- a key accept may settle only in part -------------------------------------------------------


def _buttons_two_and_four_lost_on_the_speaker_four_in_the_service(site: FakeSite) -> None:
    # Button 4 went from both sides (a difference only the last-known-good sees, which accept
    # settles); button 2 went from the speaker only (the service still holds it, a fault accept
    # cannot settle). A pass merges both into one short key.
    speaker = site.speakers["192.0.2.11"]
    speaker.presets = _without_presets(speaker.presets, {"2", "4"})
    site.stored["192.0.2.11"] = _without_rows(site.stored["192.0.2.11"], {4})


def _moved_to_the_bose_cloud_under_another_account(site: FakeSite) -> None:
    # What a factory reset does: the account changed (a difference against last-known-good,
    # which accept settles) and the account URL points at the Bose cloud (which it cannot).
    speaker = site.speakers["192.0.2.11"]
    speaker.info = speaker.info.replace(b"<margeAccountUUID>1000001<", b"<margeAccountUUID>1000002<").replace(
        b"<margeURL>http://192.0.2.11:8000<", b"<margeURL>https://streaming.bose.com<"
    )


def test_a_merged_short_whose_speaker_side_still_stands_is_kept_and_not_re_announced(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _buttons_two_and_four_lost_on_the_speaker_four_in_the_service(home_site)
    short = AlertKey(K.SHORT, ONE)
    alerted = _pass(home_site, settings, at=NOW + STEP)
    assert alerted.folded.alerts == (short,)
    assert alerted.folded.keys[short].accept_may_fix
    _deliver_everything(settings, alerted)
    before = _state(settings).watch.keys[short]

    outcome = _accept(home_site, settings, at=NOW + 2 * STEP)
    # The new last-known-good settles button 4; button 2 is still missing on the speaker while
    # the service holds it, so the key stands, with its streak, its alert and its cooldown.
    assert short not in outcome.acceptance.cleared
    assert outcome.acceptance.kept == (short,)
    assert _slots(outcome, ONE) == ((1, 2, 3, 4, 5, 6), (1, 3, 5, 6))
    assert _state(settings).watch.keys[short] == before

    after = _pass(home_site, settings, at=NOW + 3 * STEP)
    assert (after.folded.alerts, after.folded.recoveries) == ((), ())
    assert _message(after) is None
    assert after.folded.keys[short].detail == "button(s) 2 missing on the speaker"


def test_a_merged_fell_off_whose_bose_cloud_side_still_stands_is_kept_and_not_re_announced(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _moved_to_the_bose_cloud_under_another_account(home_site)
    fell_off = AlertKey(K.FELL_OFF, ONE)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW + STEP))
    alerted = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert alerted.folded.alerts == (fell_off,)
    assert alerted.folded.keys[fell_off].accept_may_fix
    _deliver_everything(settings, alerted)

    outcome = _accept(home_site, settings, at=NOW + 3 * STEP)
    assert fell_off not in outcome.acceptance.cleared
    assert outcome.acceptance.kept == (fell_off,)
    assert _state(settings).watch.baselines[ONE].account == "1000002"

    # Its threshold is 2: a key accept had dropped would start over and alert again on the
    # second pass after it, as a new fault.
    for step in (4, 5):
        after = _pass(home_site, settings, at=NOW + step * STEP)
        assert (after.folded.alerts, after.folded.recoveries) == ((), ())
        _deliver_everything(settings, after)


# --- retiring -----------------------------------------------------------------------------------


def test_a_speaker_the_service_no_longer_lists_is_retired_with_all_its_keys(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.list_only("192.0.2.12")
    home_site.stored["192.0.2.11"] = (FIXTURES / "service" / "stored_one_slot_differs.json").read_bytes()
    _pass(home_site, settings, at=NOW + STEP)
    fell_off, disagrees = AlertKey(K.FELL_OFF, ONE), AlertKey(K.DISAGREES, ONE)
    assert {fell_off, disagrees} <= set(_state(settings).watch.keys)

    outcome = _accept(home_site, settings, at=NOW + 2 * STEP)
    assert [b.device.device_id for b in outcome.acceptance.retired] == [ONE]
    assert outcome.acceptance.retiring_judged
    assert ONE not in {a.device_id for a in outcome.acceptance.accepted}
    assert set(outcome.acceptance.cleared) >= {fell_off, disagrees}
    saved = _state(settings).watch
    assert set(saved.baselines) == {TWO}
    assert not [key for key in saved.keys if key.subject == ONE]

    # Retired: no longer expected, so no longer read at its last known address.
    home_site.requests.clear()
    after = _pass(home_site, settings, at=NOW + 3 * STEP)
    assert not [r for r in home_site.requests if "192.0.2.11:8090" in r]
    assert not [f for f in after.findings if f.subject == ONE]


def test_nothing_is_retired_while_the_service_is_down(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.list_only("192.0.2.12")
    _pass(home_site, settings, at=NOW + STEP)
    path = state_file(settings.state)
    before = path.read_bytes()
    home_site.service_up = False

    outcome = _accept(home_site, settings, at=NOW + 2 * STEP)
    assert outcome.acceptance.retired == ()
    assert not outcome.acceptance.retiring_judged
    # Without the service no speaker is complete either (its copy of the presets was not read),
    # so there is nothing to decide and nothing is written.
    assert not outcome.acceptance.decided
    assert {n.reason for n in outcome.acceptance.not_accepted} == {Incomplete.NO_STORED_COPY}
    assert not outcome.saved
    assert path.read_bytes() == before


def test_nothing_is_retired_while_the_device_list_holds_an_entry_that_is_not_an_address(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Speaker 1 is listed, but under a key that is not an address, so the list read names only
    # Speaker 2. Retiring cannot be undone, and the entry not read may well be Speaker 1.
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.list_devices(
        {
            "speaker-1.local": {"info": {"device_id": ONE, "name": "Speaker 1"}},
            "192.0.2.12": {"info": {"device_id": TWO, "name": "Speaker 2"}},
        }
    )

    outcome = _accept(home_site, settings, at=NOW + STEP)
    assert outcome.site.unreadable_device_entries == ("speaker-1.local",)
    assert outcome.acceptance.retired == ()
    assert not outcome.acceptance.retiring_judged
    assert set(_state(settings).watch.baselines) == {ONE, TWO}


# --- dry run ------------------------------------------------------------------------------------


def test_a_dry_run_saves_nothing_and_decides_what_a_real_run_then_does(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _button_two_removed_in_the_player(home_site)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW + STEP))
    path = state_file(settings.state)
    before = path.read_bytes()

    dry = _accept(home_site, settings, at=NOW + 2 * STEP, request=AcceptRequest(dry_run=True))
    assert (dry.dry_run, dry.saved) == (True, False)
    assert path.read_bytes() == before

    real = _accept(home_site, settings, at=NOW + 2 * STEP)
    assert real.saved
    assert dry.acceptance == real.acceptance
    assert dry.acceptance.cleared == (AlertKey(K.SHORT, ONE),)


def test_a_dry_run_sweeps_a_temporary_a_crashed_save_left_and_still_saves_nothing(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The load under the lock removes what a hard exit left mid-save, for a dry run as for a real
    # accept: the lock rules out a save still writing it. That is the one change a dry run makes.
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _button_two_removed_in_the_player(home_site)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW + STEP))
    path = state_file(settings.state)
    leftover = path.with_name(".state.json.k3x_9q.tmp")
    leftover.write_bytes(b'{"schema_version": 1, "wat')
    before = path.read_bytes()

    dry = _accept(home_site, settings, at=NOW + 2 * STEP, request=AcceptRequest(dry_run=True))
    assert (dry.dry_run, dry.saved) == (True, False)
    # Decided, so a real accept would have saved: only the dry run keeps the file as it was.
    assert dry.acceptance.cleared == (AlertKey(K.SHORT, ONE),)
    assert not leftover.exists()
    assert path.read_bytes() == before
    assert sorted(p.name for p in path.parent.iterdir() if p.name != "state.json.lock") == ["state.json"]


def test_a_dry_run_with_no_lock_file_present_still_takes_the_lock_like_a_real_accept(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # A state directory with no lock file yet (removed by hand, or never locked): a dry run must
    # still take the lock, never read without it.
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _button_two_removed_in_the_player(home_site)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW + STEP))
    path = state_file(settings.state)
    lock_path = path.with_name("state.json.lock")
    lock_path.unlink(missing_ok=True)
    before = path.read_bytes()
    # The stop check after the read runs inside the hold: another open of the lock must be refused there.
    while_held: list[str] = []

    def held_check() -> bool:
        while_held.append(try_lock_from_another_thread(lock_path))
        return False

    dry = _accept(home_site, settings, at=NOW + 2 * STEP, request=AcceptRequest(dry_run=True, stopping=held_check))
    assert (dry.dry_run, dry.saved) == (True, False)
    assert dry.acceptance.cleared == (AlertKey(K.SHORT, ONE),)
    assert path.read_bytes() == before
    assert while_held == ["timed out"]
    # Released, the lock file is left exactly as a real accept leaves it: kept (filelock's own
    # rule for every holder).
    assert lock_path.exists()

    # Another holder makes a dry run wait too: it is not a lock-free read.
    said: list[Path] = []
    with HeldElsewhere(_accept_store(settings), free_on=3) as store:
        waited = _accept(
            home_site,
            settings,
            at=NOW + 3 * STEP,
            store=store,
            request=AcceptRequest(dry_run=True, on_wait=said.append, stopping=lambda: False),
        )
    assert store.attempts == [1.0, 1.0, 1.0]
    assert said == [lock_path]
    assert not waited.saved

    # The store is left usable: a real accept right after still settles and saves.
    real = _accept(home_site, settings, at=NOW + 4 * STEP)
    assert real.saved


# --- the state file ------------------------------------------------------------------------------


def test_accept_refuses_a_missing_state_file_before_reading_anything(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with pytest.raises(StateFileMissingError) as refused:
        _accept(home_site, settings, at=NOW)
    assert refused.value.path == state_file(settings.state)
    assert home_site.requests == []
    assert not state_file(settings.state).parent.exists()


def test_accept_refuses_a_missing_state_file_in_an_existing_directory(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    state_file(settings.state).parent.mkdir(parents=True)
    with pytest.raises(StateFileMissingError):
        _accept(home_site, settings, at=NOW)
    assert home_site.requests == []
    # Refused before the lock: no lock file either, which under sudo would be root's.
    assert list(state_file(settings.state).parent.iterdir()) == []


def test_accept_leaves_a_corrupt_state_file_for_serve(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    path = state_file(settings.state)
    path.write_bytes(b"{not json")
    home_site.requests.clear()
    with pytest.raises(StateFileCorruptError) as refused:
        _accept(home_site, settings, at=NOW + STEP)
    assert refused.value.path == path
    assert path.read_bytes() == b"{not json"
    assert home_site.requests == []


# --- the lock and the deadline -------------------------------------------------------------------


def test_accept_waits_for_a_held_lock_says_so_once_and_then_accepts(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    said: list[Path] = []
    with HeldElsewhere(_accept_store(settings), free_on=3) as store:
        outcome = _accept(
            home_site,
            settings,
            at=NOW + STEP,
            store=store,
            request=AcceptRequest(on_wait=said.append, stopping=lambda: False),
        )
    assert store.attempts == [1.0, 1.0, 1.0]
    assert said == [state_file(settings.state).with_name("state.json.lock")]
    assert outcome.saved


def test_accept_gives_up_at_the_bound_having_read_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    before = state_file(settings.state).read_bytes()
    home_site.requests.clear()
    timers = RecordingTimers()
    said: list[Path] = []
    with HeldElsewhere(_accept_store(settings)) as store, pytest.raises(StateLockBusyError) as refused:
        _accept(
            home_site,
            settings,
            at=NOW + STEP,
            store=store,
            config=_config(settings, timers=timers, lock_wait_s=3),
            request=AcceptRequest(on_wait=said.append, stopping=lambda: False),
        )
    assert refused.value.timeout_s == 3
    assert store.attempts == [1.0, 1.0, 1.0]
    assert len(said) == 1
    assert home_site.requests == []
    assert timers.events == []
    assert state_file(settings.state).read_bytes() == before


def test_a_stop_during_the_lock_wait_ends_accept_within_a_slice(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.requests.clear()
    with HeldElsewhere(_accept_store(settings)) as store, pytest.raises(StateLockWaitStoppedError):
        _accept(
            home_site,
            settings,
            at=NOW + STEP,
            store=store,
            request=AcceptRequest(stopping=lambda: len(store.attempts) >= 2),
        )
    assert store.attempts == [1.0, 1.0]
    assert home_site.requests == []


def test_a_stop_asked_for_during_the_read_saves_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _button_two_removed_in_the_player(home_site)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW + STEP))
    path = state_file(settings.state)
    before = path.read_bytes()
    home_site.requests.clear()

    outcome = _accept(
        home_site, settings, at=NOW + 2 * STEP, request=AcceptRequest(stopping=lambda: bool(home_site.requests))
    )
    assert outcome.stopped
    assert not outcome.saved
    assert outcome.acceptance.decided
    assert path.read_bytes() == before


def test_the_deadline_is_armed_only_once_the_lock_is_held_and_closed_after(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    events: list[str] = []
    timers = RecordingTimers(events)
    with HeldElsewhere(_accept_store(settings), free_on=2, events=events) as store:
        _accept(
            home_site,
            settings,
            at=NOW + STEP,
            store=store,
            config=_config(settings, timers=timers),
            request=AcceptRequest(stopping=lambda: False),
        )
    assert events == ["lock held", "timer start 300", "lock released", "timer cancel"]
    assert timers.running == 0
