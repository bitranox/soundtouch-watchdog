"""The alert policy: one pass's findings folded into every key's streak, and what is due to send.

Ported from the owner's alarm module, per key instead of per site. A single bad reading is not a
fault (a speaker asleep, booting, on flaky WiFi), so what is worth waking somebody for is a STREAK
of passes. Three things can happen to a key in one pass:

    found                    the streak grows; at its threshold an alert is due, after a hold
    absent and observed      the fault is gone; a recovery is due once if it had alerted
    absent, not observed     nothing was learned; the key is HELD exactly as it was

A due alert is never booked by the fold: only ``mark_delivered`` starts the cooldown, so a message
nobody received cannot silence the next one.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.domain.classify import classify_site
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.observe import Observed, observe
from soundtouch_watchdog.domain.policy import (
    AlertPolicy,
    Folded,
    UnreachableScope,
    confirm,
    fold,
    mark_delivered,
    record_delivery,
)
from soundtouch_watchdog.domain.readings import DeviceRef, ServiceReading, ServiceStatus, SiteReading, SpeakerReading
from soundtouch_watchdog.domain.watch import AlertKey, KeyState

if TYPE_CHECKING:
    from collections.abc import Mapping

TOLERANCE_S = WatchdogSettings().clock_tolerance_s

K = FindingKind
ONE = "F0F000000001"
TWO = "F0F000000002"
UNREACHABLE_ONE = Finding(K.UNREACHABLE, ONE, "Speaker 1", "did not answer")
SHORT_ONE = Finding(K.SHORT, ONE, "Speaker 1", "button(s) 3 missing on the speaker")
KEY = AlertKey.of(UNREACHABLE_ONE)
COOLDOWN_S = 600
HOLD_S = 300

#: The pass could read speaker ONE completely, so a finding it did not raise is gone.
SEEN = Observed(
    speakers={ONE: frozenset(K)},
    device_list=True,
    registry=True,
    registry_read=True,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=True,
)
#: The pass could not read speaker ONE at all, so it says nothing about ONE's keys.
UNSEEN = Observed(
    speakers={},
    device_list=True,
    registry=True,
    registry_read=True,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=False,
)


def _policy(*, unreachable: int = 2, hold_s: int = 0) -> AlertPolicy:
    thresholds = dict.fromkeys(FindingKind, 1)
    thresholds[K.UNREACHABLE] = unreachable
    return AlertPolicy(
        thresholds=thresholds, cooldown_s=COOLDOWN_S, confirm_hold_s=hold_s, unreachable_scope=UnreachableScope.SPEAKER
    )


def _pass(
    keys: Mapping[AlertKey, KeyState],
    *findings: Finding,
    now: int,
    observed: Observed = SEEN,
    policy: AlertPolicy | None = None,
) -> Folded:
    return fold(keys, findings, observed, now=now, policy=policy or _policy())


def _alerted(folded: Folded, *, now: int) -> dict[AlertKey, KeyState]:
    """Deliver every due alert, as a notifier that worked would."""
    return dict(mark_delivered(folded, alerts=folded.alerts, recoveries=(), now=now))


# --- streaks and thresholds --------------------------------------------------------------------


def test_one_finding_under_the_threshold_starts_a_streak_and_says_nothing() -> None:
    folded = _pass({}, UNREACHABLE_ONE, now=100)
    assert folded.alerts == ()
    assert folded.keys[KEY].streak == 1


def test_the_threshold_pass_makes_the_alert_due() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    second = _pass(first.keys, UNREACHABLE_ONE, now=200)
    assert second.alerts == (KEY,)
    assert second.keys[KEY].streak == 2


def test_each_key_keeps_its_own_streak() -> None:
    # Two faults must not add their passes into an alert neither earned, and one must not clear
    # the other: a speaker short of presets that also went quiet is still short.
    first = _pass({}, UNREACHABLE_ONE, now=100, policy=_policy(unreachable=3))
    second = _pass(first.keys, SHORT_ONE, now=200, observed=UNSEEN, policy=_policy(unreachable=3))
    assert second.keys[KEY].streak == 1
    assert second.keys[AlertKey.of(SHORT_ONE)].streak == 1


def test_one_fault_reported_twice_in_a_pass_counts_once() -> None:
    folded = _pass({}, UNREACHABLE_ONE, replace(UNREACHABLE_ONE, detail="refused"), now=100)
    assert folded.keys[KEY].streak == 1


# --- a pass that learned nothing holds the key ------------------------------------------------


def test_an_unobserved_pass_holds_the_streak_exactly() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    held = _pass(first.keys, now=200, observed=UNSEEN)
    assert held.keys == first.keys
    assert held.alerts == held.recoveries == ()


def test_a_fault_interrupted_by_unobserved_passes_still_reaches_its_threshold() -> None:
    folded = _pass({}, UNREACHABLE_ONE, now=100)
    folded = _pass(folded.keys, now=200, observed=UNSEEN)
    folded = _pass(folded.keys, now=300, observed=UNSEEN)
    folded = _pass(folded.keys, UNREACHABLE_ONE, now=400)
    assert folded.alerts == (KEY,)


def test_a_present_finding_counts_even_when_its_absence_would_not_clear_it() -> None:
    # covers() decides only what an ABSENT finding means; a finding the pass raised is evidence
    # whatever the reading could otherwise speak for.
    first = _pass({}, UNREACHABLE_ONE, now=100, observed=UNSEEN)
    second = _pass(first.keys, UNREACHABLE_ONE, now=200, observed=UNSEEN)
    assert second.alerts == (KEY,)


# --- clearing and recovery ---------------------------------------------------------------------


def test_an_observed_absence_clears_a_key_that_never_alerted_without_a_recovery() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    cleared = _pass(first.keys, now=200)
    assert KEY not in cleared.keys
    assert cleared.recoveries == ()


def test_a_recovery_is_due_once_after_a_delivered_alert() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    second = _pass(first.keys, UNREACHABLE_ONE, now=200)
    cleared = _pass(_alerted(second, now=200), now=300)
    assert cleared.recoveries == (KEY,)
    done = mark_delivered(cleared, alerts=(), recoveries=cleared.recoveries, now=300)
    assert _pass(done, now=400).recoveries == ()


def test_an_undelivered_recovery_stays_due() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    second = _pass(first.keys, UNREACHABLE_ONE, now=200)
    cleared = _pass(_alerted(second, now=200), now=300)
    assert _pass(cleared.keys, now=400).recoveries == (KEY,)


def test_an_alert_nobody_took_stays_owed_after_its_fault_clears_and_goes_out_with_its_recovery() -> None:
    # The hourly floor (or a failing notifier) kept the alert from going out; the fault cleared.
    policy = _policy(unreachable=1)
    due = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    assert due.alerts == (KEY,)
    cleared = _pass(due.keys, now=700, policy=policy)
    assert (cleared.alerts, cleared.recoveries) == ((KEY,), (KEY,))
    assert cleared.keys[KEY].due_at == 100
    # Still owed on the next pass, then settled by the one message that carries both.
    later = _pass(cleared.keys, now=1300, policy=policy)
    assert (later.alerts, later.recoveries) == ((KEY,), (KEY,))
    done = mark_delivered(later, alerts=later.alerts, recoveries=later.recoveries, now=1300)
    quiet = _pass(done, now=1400, policy=policy)
    assert (quiet.alerts, quiet.recoveries) == ((), ())
    # The cooldown runs from the delivery: the same fault back at once is not sent again.
    assert _pass(quiet.keys, UNREACHABLE_ONE, now=1500, policy=policy).alerts == ()


def test_an_owed_alert_whose_fault_returns_is_sent_once_with_no_recovery() -> None:
    policy = _policy(unreachable=1)
    due = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    cleared = _pass(due.keys, now=700, policy=policy)
    back = _pass(cleared.keys, UNREACHABLE_ONE, now=1300, policy=policy)
    assert (back.alerts, back.recoveries) == ((KEY,), ())
    state = back.keys[KEY]
    assert (state.alerted, state.due_at, state.first_seen_at) == (False, 100, 100)


def test_an_owed_alert_of_a_kind_switched_off_everywhere_is_owed_no_longer() -> None:
    due = _pass({}, UNREACHABLE_ONE, now=100, policy=_policy(unreachable=1))
    silenced = AlertPolicy(
        thresholds=dict.fromkeys(FindingKind, 1),
        cooldown_s=COOLDOWN_S,
        confirm_hold_s=0,
        unreachable_scope=UnreachableScope.SPEAKER,
        unrouted=frozenset({K.UNREACHABLE}),
    )
    cleared = _pass(due.keys, now=700, policy=silenced)
    assert cleared.alerts == ()
    assert cleared.keys[KEY].due_at is None


def test_a_repeat_after_the_cooldown_is_not_owed_once_its_fault_clears() -> None:
    # The owner holds the first alert, so a reminder nobody took is not kept for a fault now gone.
    policy = _policy(unreachable=1)
    sent = _alerted(_pass({}, UNREACHABLE_ONE, now=100, policy=policy), now=100)
    repeat = _pass(sent, UNREACHABLE_ONE, now=100 + COOLDOWN_S, policy=policy)
    assert repeat.alerts == (KEY,)
    cleared = _pass(repeat.keys, now=200 + COOLDOWN_S, policy=policy)
    assert (cleared.alerts, cleared.recoveries) == ((), (KEY,))


def test_a_fault_back_before_its_recovery_went_out_continues_its_episode() -> None:
    # Threshold 1, so only the cooldown can hold the alert back: the owner still has the first one.
    policy = _policy(unreachable=1)
    sent = _alerted(_pass({}, UNREACHABLE_ONE, now=100, policy=policy), now=100)
    cleared = _pass(sent, now=300, policy=policy)
    back = _pass(cleared.keys, UNREACHABLE_ONE, now=400, policy=policy)
    assert back.recoveries == ()
    assert back.alerts == (), "inside the cooldown of the alert the owner already has"
    state = back.keys[KEY]
    assert (state.alerted, state.streak, state.first_seen_at) == (True, 1, 100)


# --- cooldown and delivery ---------------------------------------------------------------------


def test_a_due_alert_is_not_booked_by_the_fold() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    second = _pass(first.keys, UNREACHABLE_ONE, now=200)
    assert second.keys[KEY].last_alert_at is None
    assert _pass(second.keys, UNREACHABLE_ONE, now=201).alerts == (KEY,), "still due while unsent"


def test_the_cooldown_suppresses_a_repeat_and_expires() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    second = _pass(first.keys, UNREACHABLE_ONE, now=100)
    sent = _alerted(second, now=100)
    assert _pass(sent, UNREACHABLE_ONE, now=100 + COOLDOWN_S - 1).alerts == ()
    assert _pass(sent, UNREACHABLE_ONE, now=100 + COOLDOWN_S).alerts == (KEY,)


def test_a_delivered_alert_records_when_and_arms_the_recovery() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    second = _pass(first.keys, UNREACHABLE_ONE, now=200)
    state = _alerted(second, now=250)[KEY]
    assert (state.alerted, state.last_alert_at) == (True, 250)


def test_a_first_alert_at_clock_zero_is_not_mistaken_for_one_already_sent() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=0)
    assert _pass(first.keys, UNREACHABLE_ONE, now=0).alerts == (KEY,)


# --- the confirm hold --------------------------------------------------------------------------


def test_a_due_alert_is_held_before_it_is_sent() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    folded = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    assert folded.alerts == ()
    assert folded.recheck_at == 100 + HOLD_S


def test_a_fault_still_found_after_the_hold_is_sent() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    assert _pass(held.keys, UNREACHABLE_ONE, now=100 + HOLD_S, policy=policy).alerts == (KEY,)


def test_a_recheck_before_the_hold_is_over_keeps_it_pending() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    early = _pass(held.keys, UNREACHABLE_ONE, now=100 + HOLD_S - 1, policy=policy)
    assert early.alerts == ()
    assert early.recheck_at == 100 + HOLD_S


def test_a_speaker_back_during_the_hold_is_never_reported() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    back = _pass(held.keys, now=100 + HOLD_S, policy=policy)
    assert back.alerts == back.recoveries == ()
    assert KEY not in back.keys


def test_an_unobserved_recheck_keeps_the_hold_pending() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    unknown = _pass(held.keys, now=100 + HOLD_S, observed=UNSEEN, policy=policy)
    assert unknown.alerts == ()
    assert unknown.keys == held.keys


def test_nothing_pending_means_no_recheck() -> None:
    assert _pass({}, UNREACHABLE_ONE, now=100, policy=_policy(hold_s=HOLD_S)).recheck_at is None


# --- the policy itself -------------------------------------------------------------------------


def test_a_policy_must_name_a_threshold_for_every_kind() -> None:
    thresholds = dict.fromkeys(FindingKind, 1)
    del thresholds[K.WEDGED]
    with pytest.raises(ValueError, match="wedged"):
        AlertPolicy(
            thresholds=thresholds, cooldown_s=COOLDOWN_S, confirm_hold_s=0, unreachable_scope=UnreachableScope.SPEAKER
        )


@pytest.mark.parametrize("bad", [0, -1])
def test_a_threshold_below_one_is_refused(bad: int) -> None:
    thresholds = dict.fromkeys(FindingKind, 1)
    thresholds[K.SHORT] = bad
    with pytest.raises(ValueError, match="short"):
        AlertPolicy(
            thresholds=thresholds, cooldown_s=COOLDOWN_S, confirm_hold_s=0, unreachable_scope=UnreachableScope.SPEAKER
        )


# --- end to end through classify and observe ---------------------------------------------------


def test_a_speaker_that_went_quiet_holds_its_short_streak_through_real_readings() -> None:
    # The one-fault-two-ways trap on real readings: a short speaker that then does not answer
    # raises no `short` finding, and that must not read as "no longer short".
    device = DeviceRef("192.0.2.11", ONE, "Speaker 1")
    quiet = SiteReading(
        ServiceReading(ServiceStatus.UP, version="v0.137.1"), (SpeakerReading(device, reachable=False),)
    )
    keys: dict[AlertKey, KeyState] = {AlertKey.of(SHORT_ONE): KeyState.first(SHORT_ONE, now=100)}
    observed = observe(quiet, expected=frozenset({ONE}), last_seen={}, stations_probed=False)
    folded = fold(
        keys,
        classify_site(quiet, now=200, clock_tolerance_s=TOLERANCE_S),
        observed,
        now=200,
        policy=_policy(unreachable=5),
    )
    assert folded.keys[AlertKey.of(SHORT_ONE)] == keys[AlertKey.of(SHORT_ONE)]
    assert folded.keys[KEY].streak == 1


# --- a fault that keeps coming back ------------------------------------------------------------


def _recovered(policy: AlertPolicy) -> Mapping[AlertKey, KeyState]:
    """ONE alerted at 100 and its recovery delivered at 200."""
    sent = _alerted(_pass({}, UNREACHABLE_ONE, now=100, policy=policy), now=100)
    cleared = _pass(sent, now=200, policy=policy)
    return mark_delivered(cleared, alerts=(), recoveries=cleared.recoveries, now=200)


def test_a_new_episode_inside_the_cooldown_is_suppressed_and_owes_no_recovery() -> None:
    # Ported from the owner's alarm: one alert per cooldown, however often the fault flaps. A
    # speaker short for two passes out of three would otherwise mail twice every half hour.
    policy = _policy(unreachable=1)
    back = _pass(_recovered(policy), UNREACHABLE_ONE, now=300, policy=policy)
    assert back.alerts == ()
    assert _pass(back.keys, now=400, policy=policy).recoveries == ()


def test_the_cooldown_outlives_a_suppressed_episode() -> None:
    # A third episode is what shows it: the suppressed second one clearing must not take the
    # cooldown of the first alert with it, or the fault flapping on every other pass mails again.
    policy = _policy(unreachable=1)
    suppressed = _pass(_recovered(policy), UNREACHABLE_ONE, now=300, policy=policy)
    cleared = _pass(suppressed.keys, now=400, policy=policy)
    assert _pass(cleared.keys, UNREACHABLE_ONE, now=500, policy=policy).alerts == ()


def test_a_new_episode_still_standing_when_the_cooldown_ends_is_sent() -> None:
    policy = _policy(unreachable=1)
    back = _pass(_recovered(policy), UNREACHABLE_ONE, now=300, policy=policy)
    assert _pass(back.keys, UNREACHABLE_ONE, now=100 + COOLDOWN_S, policy=policy).alerts == (KEY,)


@pytest.mark.parametrize("observed", [SEEN, UNSEEN], ids=["observed", "unobserved"])
def test_a_recovered_key_is_forgotten_once_its_cooldown_is_over(observed: Observed) -> None:
    policy = _policy(unreachable=1)
    quiet = _recovered(policy)
    assert KEY in _pass(quiet, now=100 + COOLDOWN_S - 1, observed=observed, policy=policy).keys
    assert KEY not in _pass(quiet, now=100 + COOLDOWN_S, observed=observed, policy=policy).keys


# --- what the loop needs to schedule a recheck -------------------------------------------------


def test_a_held_alert_is_named_so_the_loop_knows_what_pass_confirms_it() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    assert _pass({}, UNREACHABLE_ONE, now=100, policy=policy).pending == (KEY,)
    assert _pass({}, UNREACHABLE_ONE, now=100, policy=_policy()).pending == ()


def test_an_unobserved_recheck_leaves_the_hold_pending_but_asks_for_no_recheck_in_the_past() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    unknown = _pass(held.keys, now=100 + HOLD_S, observed=UNSEEN, policy=policy)
    assert unknown.pending == (KEY,)
    assert unknown.recheck_at is None


def test_a_recheck_pass_moves_only_the_keys_waiting_on_a_hold() -> None:
    # The thresholds are measured in regular passes; a recheck must not count for the others.
    policy = _policy(hold_s=HOLD_S)
    first = _pass({}, SHORT_ONE, UNREACHABLE_ONE, now=0, policy=policy)
    assert first.pending == (AlertKey.of(SHORT_ONE),)
    rechecked = confirm(first.keys, (SHORT_ONE, UNREACHABLE_ONE), SEEN, now=HOLD_S, policy=policy)
    assert rechecked.alerts == (AlertKey.of(SHORT_ONE),)
    assert rechecked.keys[KEY] == first.keys[KEY]


def test_a_recheck_pass_clears_a_held_key_the_speaker_is_back_for() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    assert KEY not in confirm(held.keys, (), SEEN, now=100 + HOLD_S, policy=policy).keys


def test_a_repeat_alert_after_the_cooldown_is_held_again() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=0, policy=policy)
    sent = _alerted(_pass(held.keys, UNREACHABLE_ONE, now=HOLD_S, policy=policy), now=HOLD_S)
    repeat = _pass(sent, UNREACHABLE_ONE, now=HOLD_S + COOLDOWN_S, policy=policy)
    assert repeat.alerts == ()
    assert repeat.pending == (KEY,)


# --- delivery ----------------------------------------------------------------------------------


def test_only_what_the_fold_made_due_can_be_booked() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    stray = AlertKey(K.WEDGED, TWO)
    marked = mark_delivered(first, alerts=(KEY, stray), recoveries=(KEY, stray), now=100)
    assert marked == first.keys, "a streak of 1 below its threshold was never due, and TWO is unknown"


def test_a_partial_delivery_books_what_went_out_and_leaves_the_rest_due() -> None:
    other = Finding(K.UNREACHABLE, TWO, "Speaker 2", "did not answer")
    first = _pass({}, UNREACHABLE_ONE, other, now=100)
    second = _pass(first.keys, UNREACHABLE_ONE, other, now=200)
    assert second.alerts == (KEY, AlertKey.of(other)), "in key order"
    marked = mark_delivered(second, alerts=(KEY,), recoveries=(), now=200)
    assert _pass(marked, UNREACHABLE_ONE, other, now=300).alerts == (AlertKey.of(other),)


def test_a_recovery_stays_due_through_a_pass_that_could_not_see_the_key() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    cleared = _pass(_alerted(_pass(first.keys, UNREACHABLE_ONE, now=200), now=200), now=300)
    assert _pass(cleared.keys, now=400, observed=UNSEEN).recoveries == (KEY,)


# --- what nobody received stays due (decision 9) -----------------------------------------------
# The serve loop saves the fold before it delivers. A message that could not be delivered, or a
# crash between that save and the delivery record, must leave the alert or recovery due on the
# next pass, whichever kind of pass that is.


def test_a_held_alert_nobody_received_is_due_again_on_the_next_pass_that_finds_it() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    confirmed = _pass(held.keys, UNREACHABLE_ONE, now=100 + HOLD_S, policy=policy)
    assert confirmed.alerts == (KEY,)
    again = _pass(confirmed.keys, UNREACHABLE_ONE, now=100 + HOLD_S + 600, policy=policy)
    assert again.alerts == (KEY,), "not held a second time: its hold is over"


def test_a_confirmed_alert_nobody_received_is_due_again_on_the_next_recheck() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100, policy=policy)
    confirmed = confirm(held.keys, (UNREACHABLE_ONE,), SEEN, now=100 + HOLD_S, policy=policy)
    assert confirmed.alerts == (KEY,)
    again = confirm(confirmed.keys, (UNREACHABLE_ONE,), SEEN, now=100 + HOLD_S + 60, policy=policy)
    assert again.alerts == (KEY,)


@pytest.mark.parametrize("observed", [SEEN, UNSEEN], ids=["observed", "unobserved"])
def test_a_recovery_nobody_received_is_due_again_on_the_next_recheck(observed: Observed) -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    cleared = _pass(_alerted(_pass(first.keys, UNREACHABLE_ONE, now=200), now=200), now=300)
    assert cleared.recoveries == (KEY,)
    assert confirm(cleared.keys, (), observed, now=400, policy=_policy()).recoveries == (KEY,)


# --- recording a delivery over the state as it is now -------------------------------------------
# Delivery happens outside the state lock, so ``accept`` may have changed the keys between the
# pass's save and the delivery record. The record applies the delivery marks to the keys as they
# are loaded then, never the pass's own copy of them.


def _due_for_one_and_two() -> Folded:
    other = Finding(K.UNREACHABLE, TWO, "Speaker 2", "did not answer")
    first = _pass({}, UNREACHABLE_ONE, other, now=100)
    return _pass(first.keys, UNREACHABLE_ONE, other, now=200)


def test_a_delivery_record_marks_the_delivered_alert_on_the_keys_as_loaded() -> None:
    folded = _due_for_one_and_two()
    two = AlertKey(K.UNREACHABLE, TWO)
    loaded = {**folded.keys, two: replace(folded.keys[two], detail="edited meanwhile")}
    marked = record_delivery(loaded, folded, alerts=(KEY, two), recoveries=(), now=250)
    assert (marked[KEY].alerted, marked[KEY].last_alert_at) == (True, 250)
    assert marked[two].detail == "edited meanwhile", "an edit made meanwhile is kept"
    assert marked[two].last_alert_at == 250


def test_a_delivery_record_does_not_bring_back_a_key_retired_meanwhile() -> None:
    folded = _due_for_one_and_two()
    two = AlertKey(K.UNREACHABLE, TWO)
    loaded = {two: folded.keys[two]}
    marked = record_delivery(loaded, folded, alerts=folded.alerts, recoveries=(KEY,), now=250)
    assert set(marked) == {two}


def test_a_delivery_record_keeps_every_key_the_pass_did_not_make_due() -> None:
    folded = _due_for_one_and_two()
    newcomer = AlertKey(K.SHORT, ONE)
    loaded = {**folded.keys, newcomer: KeyState.first(SHORT_ONE, now=240)}
    marked = record_delivery(loaded, folded, alerts=(KEY, newcomer), recoveries=(newcomer,), now=250)
    assert marked[newcomer] == loaded[newcomer], "not due in this fold, so nothing is booked for it"


def test_a_delivery_record_settles_a_delivered_recovery_on_the_key_as_loaded() -> None:
    first = _pass({}, UNREACHABLE_ONE, now=100)
    cleared = _pass(_alerted(_pass(first.keys, UNREACHABLE_ONE, now=200), now=200), now=300)
    marked = record_delivery(cleared.keys, cleared, alerts=(), recoveries=(KEY,), now=310)
    assert (marked[KEY].alerted, marked[KEY].cleared_at, marked[KEY].streak) == (False, None, 0)
    assert _pass(marked, now=400).recoveries == ()


def test_marking_the_fold_itself_is_the_record_over_the_fold_s_own_keys() -> None:
    folded = _due_for_one_and_two()
    assert mark_delivered(folded, alerts=(KEY,), recoveries=(), now=250) == record_delivery(
        folded.keys, folded, alerts=(KEY,), recoveries=(), now=250
    )


# --- the policy and the clock ------------------------------------------------------------------


@pytest.mark.parametrize(("cooldown_s", "hold_s"), [(-1, 0), (0, -1)])
def test_a_negative_duration_is_refused(cooldown_s: int, hold_s: int) -> None:
    with pytest.raises(ValueError, match="negative"):
        AlertPolicy(
            thresholds=dict.fromkeys(FindingKind, 1),
            cooldown_s=cooldown_s,
            confirm_hold_s=hold_s,
            unreachable_scope=UnreachableScope.SPEAKER,
        )


def test_a_policy_keeps_its_own_copy_of_the_thresholds() -> None:
    thresholds = dict.fromkeys(FindingKind, 1)
    policy = AlertPolicy(
        thresholds=thresholds, cooldown_s=COOLDOWN_S, confirm_hold_s=0, unreachable_scope=UnreachableScope.SPEAKER
    )
    del thresholds[K.UNREACHABLE]
    assert fold({}, [UNREACHABLE_ONE], SEEN, now=100, policy=policy).alerts == (KEY,)


def test_an_alert_booked_by_a_clock_that_ran_ahead_does_not_silence_the_next_one_forever() -> None:
    # The clock stood a day ahead when the alert was booked, and was corrected since.
    sent = _alerted(_pass({}, UNREACHABLE_ONE, now=100, policy=_policy(unreachable=1)), now=100 + 86_400)
    assert _pass(sent, UNREACHABLE_ONE, now=200, policy=_policy(unreachable=1)).alerts == (KEY,)


def test_a_hold_armed_by_a_clock_that_ran_ahead_is_armed_again_from_now() -> None:
    policy = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass({}, UNREACHABLE_ONE, now=100 + 86_400, policy=policy)
    again = _pass(held.keys, UNREACHABLE_ONE, now=200, policy=policy)
    assert again.alerts == ()
    assert again.recheck_at == 200 + HOLD_S


# --- kinds that never reach an owner -----------------------------------------------------------


def test_an_expected_unregistered_is_tracked_but_never_made_due() -> None:
    # It masks the stored-copy kinds, so its key is kept; but it is expected, not a fault.
    unregistered = Finding(K.UNREGISTERED, ONE, "Speaker 1", "/info reports no account")
    folded = _pass({}, unregistered, now=100, policy=_policy(unreachable=1))
    assert folded.alerts == ()
    assert folded.pending == ()
    assert AlertKey.of(unregistered) in folded.keys
    again = _pass(folded.keys, now=200)
    assert again.recoveries == ()


def test_a_policy_without_a_no_speakers_threshold_is_refused() -> None:
    thresholds = dict.fromkeys(FindingKind, 1)
    del thresholds[K.NO_SPEAKERS]
    with pytest.raises(ValueError, match="no-speakers"):
        AlertPolicy(
            thresholds=thresholds, cooldown_s=COOLDOWN_S, confirm_hold_s=0, unreachable_scope=UnreachableScope.SPEAKER
        )


# --- kinds no notifier carries ------------------------------------------------------------------


def test_an_unrouted_kind_is_counted_but_never_held_or_made_due() -> None:
    policy = replace(_policy(hold_s=HOLD_S), unrouted=frozenset({FindingKind.UNREACHABLE}))
    folded = _pass({}, UNREACHABLE_ONE, now=0, policy=policy)
    for step in range(1, 5):
        folded = _pass(folded.keys, UNREACHABLE_ONE, now=step * 600, policy=policy)
    assert folded.keys[AlertKey.of(UNREACHABLE_ONE)].streak == 5
    assert (folded.alerts, folded.pending, folded.recheck_at) == ((), (), None)


def test_a_kind_that_becomes_unrouted_while_held_drops_its_hold() -> None:
    held = _pass({}, UNREACHABLE_ONE, now=0, policy=_policy(unreachable=1, hold_s=HOLD_S))
    assert held.pending
    unrouted = replace(_policy(unreachable=1, hold_s=HOLD_S), unrouted=frozenset({FindingKind.UNREACHABLE}))
    folded = _pass(held.keys, UNREACHABLE_ONE, now=600, policy=unrouted)
    assert folded.keys[AlertKey.of(UNREACHABLE_ONE)].confirm_at is None
    assert folded.pending == ()


def test_a_kind_routed_again_goes_through_the_hold_and_alerts() -> None:
    unrouted = replace(_policy(unreachable=1, hold_s=HOLD_S), unrouted=frozenset({FindingKind.UNREACHABLE}))
    quiet = _pass({}, UNREACHABLE_ONE, now=0, policy=unrouted)
    routed = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass(quiet.keys, UNREACHABLE_ONE, now=600, policy=routed)
    assert held.pending and not held.alerts
    due = _pass(held.keys, UNREACHABLE_ONE, now=600 + HOLD_S, policy=routed)
    assert [key.kind for key in due.alerts] == [FindingKind.UNREACHABLE]
