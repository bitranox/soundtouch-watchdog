"""Which keys a repair may treat as confirmed: exactly those the fold confirms (M3 G30).

A repair runs before the fold, so it cannot read the fold's answer; it asks ``is_confirmed``, which
decides "falls due" through the same code as the fold. These tests hold both against a hand-written
oracle, because a check of the predicate against itself could never fail.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import (
    AlertPolicy,
    UnreachableScope,
    confirm,
    cooldown_ends_at,
    fold,
    is_confirmed,
    mark_delivered,
)
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Mapping

    from soundtouch_watchdog.domain.watch import KeyState


TARGET = "F0F000000001"
SHORT = Finding(FindingKind.ACCOUNT_SHORT, TARGET, "Speaker 1", "button(s) 3 missing in the service's copy")
KEY = AlertKey.of(SHORT)
HOLD_S = 300
SEEN = Observed(
    speakers={TARGET: frozenset(FindingKind)},
    device_list=True,
    registry=True,
    registry_read=True,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=True,
)


@dataclass(frozen=True, slots=True)
class Case:
    """A run of passes that each find ``SHORT``, and the oracle: which of them confirm its key."""

    name: str
    threshold: int
    hold_s: int
    passes: tuple[int, ...]
    confirmed: tuple[bool, ...]
    #: Book every due alert as delivered, as a notifier that took it would.
    delivered: bool = False


CASES = (
    Case("hold-then-confirm", 1, HOLD_S, (0, 120, 299, 300), (False, False, False, True)),
    Case("threshold-two-then-hold", 2, HOLD_S, (0, 600, 899, 900), (False, False, False, True)),
    Case("no-hold-threshold-one", 1, 0, (0, 600), (True, True)),
    Case("alerted-and-found-again", 1, HOLD_S, (0, 300, 600, 900), (False, True, True, True), delivered=True),
)


def _policy(case: Case) -> AlertPolicy:
    thresholds = dict.fromkeys(FindingKind, 1)
    thresholds[FindingKind.ACCOUNT_SHORT] = case.threshold
    return AlertPolicy(
        thresholds=thresholds, cooldown_s=3600, confirm_hold_s=case.hold_s, unreachable_scope=UnreachableScope.SPEAKER
    )


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_is_confirmed_and_the_fold_both_follow_the_oracle(case: Case) -> None:
    policy = _policy(case)
    keys: Mapping[AlertKey, KeyState] = {}
    seen: list[tuple[bool, bool]] = []
    for now in case.passes:
        predicate = is_confirmed(keys.get(KEY), SHORT, now=now, policy=policy)
        folded = fold(keys, [SHORT], SEEN, now=now, policy=policy)
        prior = keys.get(KEY)
        by_fold = KEY in folded.alerts or (prior is not None and prior.alerted)
        seen.append((predicate, by_fold))
        due = folded.alerts if case.delivered else ()
        keys = mark_delivered(folded, alerts=due, recoveries=(), now=now)
    # (predicate, fold) per pass: a defect on either side shows in the one comparison.
    assert seen == [(expected, expected) for expected in case.confirmed]


def test_an_unrouted_kind_is_never_confirmed() -> None:
    # Nobody would be told of it, so the fold never makes it due; a repair must not act on it either.
    thresholds = dict.fromkeys(FindingKind, 1)
    policy = AlertPolicy(
        thresholds=thresholds,
        cooldown_s=3600,
        confirm_hold_s=0,
        unreachable_scope=UnreachableScope.SPEAKER,
        unrouted=frozenset({FindingKind.ACCOUNT_SHORT}),
    )
    assert is_confirmed(None, SHORT, now=0, policy=policy) is False


def test_a_fault_back_before_its_recovery_went_out_is_not_confirmed_on_its_return() -> None:
    # Alerted, then gone on a pass that could see it, its recovery not delivered: the key still
    # says alerted. The fault that comes back is a new appearance, which may be a person's edit in
    # progress, so the alert of the earlier one must not confirm it.
    policy = _policy(Case("returned", 1, HOLD_S, (), ()))
    keys: Mapping[AlertKey, KeyState] = {}
    for now, found in ((0, [SHORT]), (300, [SHORT]), (600, [])):
        folded = fold(keys, found, SEEN, now=now, policy=policy)
        keys = mark_delivered(folded, alerts=folded.alerts if found else (), recoveries=(), now=now)
    cleared = keys[KEY]
    assert (cleared.alerted, cleared.cleared_at) == (True, 600)
    assert is_confirmed(cleared, SHORT, now=900, policy=policy) is False


@pytest.mark.parametrize(
    ("threshold", "passes", "expected"),
    [
        # Armed on the regular pass at 0, due on the recheck at 300: both confirm it.
        (1, (0,), True),
        # One regular pass below a threshold of two: a recheck counts nothing for it.
        (2, (0,), False),
    ],
    ids=["held-key-due-on-a-recheck", "unheld-key-below-its-threshold"],
)
def test_is_confirmed_agrees_with_the_recheck_fold(threshold: int, passes: tuple[int, ...], expected: bool) -> None:
    # A repair runs on recheck passes too, where the fold is ``confirm``: only held keys move.
    policy = _policy(Case("recheck", threshold, HOLD_S, (), ()))
    keys: Mapping[AlertKey, KeyState] = {}
    for now in passes:
        keys = mark_delivered(fold(keys, [SHORT], SEEN, now=now, policy=policy), alerts=(), recoveries=(), now=now)
    recheck = confirm(keys, [SHORT], SEEN, now=HOLD_S, policy=policy)
    assert (is_confirmed(keys.get(KEY), SHORT, now=HOLD_S, policy=policy), KEY in recheck.alerts) == (
        expected,
        expected,
    )


# --- the alert cooldown: the one cause of "not confirmed" that ends at a moment known now ----------


def _recovered_inside_the_cooldown(policy: AlertPolicy) -> KeyState:
    # Found at 0 and 300 (its alert delivered at 300), gone at 600 (its recovery delivered then):
    # the key stays, quiet, only to hold the cooldown of the alert sent at 300.
    keys: Mapping[AlertKey, KeyState] = {}
    for now, found in ((0, [SHORT]), (300, [SHORT]), (600, [])):
        folded = fold(keys, found, SEEN, now=now, policy=policy)
        keys = mark_delivered(folded, alerts=folded.alerts, recoveries=folded.recoveries, now=now)
    return keys[KEY]


def test_a_fault_back_inside_the_cooldown_waits_for_the_end_of_that_cooldown() -> None:
    # Its alert went out at 300 and the cooldown is 3600 s, so the fold sends no alert for the
    # returned fault before 3900; from 3900 on the cooldown no longer holds it (a confirm hold may).
    policy = _policy(Case("cooling", 1, HOLD_S, (), ()))
    quiet = _recovered_inside_the_cooldown(policy)
    assert (quiet.streak, quiet.alerted, quiet.last_alert_at) == (0, False, 300)
    assert is_confirmed(quiet, SHORT, now=900, policy=policy) is False
    assert cooldown_ends_at(quiet, SHORT, now=900, policy=policy) == 3900
    assert cooldown_ends_at(quiet, SHORT, now=3900, policy=policy) is None


def test_a_key_its_alert_still_confirms_is_not_said_to_wait_for_its_cooldown() -> None:
    # Alerted at 300 and still found: confirmed, though its cooldown runs until 3900.
    policy = _policy(Case("alerted", 1, HOLD_S, (), ()))
    keys: Mapping[AlertKey, KeyState] = {}
    for now in (0, 300):
        folded = fold(keys, [SHORT], SEEN, now=now, policy=policy)
        keys = mark_delivered(folded, alerts=folded.alerts, recoveries=(), now=now)
    assert is_confirmed(keys[KEY], SHORT, now=900, policy=policy) is True
    assert cooldown_ends_at(keys[KEY], SHORT, now=900, policy=policy) is None


def test_an_unrouted_kind_inside_its_cooldown_is_not_said_to_wait_for_it() -> None:
    # Nobody is told of the kind, so it is never confirmed, cooldown or not: an end of the
    # cooldown would name a moment after which it is still not confirmed.
    routed = _policy(Case("cooling", 1, HOLD_S, (), ()))
    quiet = _recovered_inside_the_cooldown(routed)
    unrouted = replace(routed, unrouted=frozenset({FindingKind.ACCOUNT_SHORT}))
    assert cooldown_ends_at(quiet, SHORT, now=900, policy=unrouted) is None
