"""An ``unreachable`` alert waits while a ``wifi-link`` alert already says why the speaker is gone."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from soundtouch_watchdog.domain.findings import SITE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, Folded, UnreachableScope, confirm, fold
from soundtouch_watchdog.domain.routing import MessageRouting, NotifierSwitches
from soundtouch_watchdog.domain.watch import AlertKey, KeyState

K = FindingKind
NOW = 1_790_519_100
ONE, TWO = "F0F000000001", "F0F000000002"
NAMES = {ONE: "Kitchen", TWO: "Bath"}
SPEAKER = AlertPolicy(
    thresholds=dict.fromkeys(FindingKind, 1),
    cooldown_s=3600,
    confirm_hold_s=0,
    unreachable_scope=UnreachableScope.SPEAKER,
)
SITE = replace(SPEAKER, unreachable_scope=UnreachableScope.SITE)
SITE_KEY = AlertKey(K.UNREACHABLE, SITE_SUBJECT)
BOTH = frozenset({ONE, TWO})


def _link(subject: str) -> Finding:
    return Finding(K.WIFI_LINK, subject, NAMES[subject], "21 of 60 Wi-Fi checks failed in the last hour")


def _down(subject: str) -> Finding:
    return Finding(K.UNREACHABLE, subject, NAMES[subject], "no answer")


def _key(kind: FindingKind, subject: str) -> AlertKey:
    return AlertKey(kind, subject)


def _seen(bad: frozenset[str]) -> Observed:
    return Observed(
        speakers=dict.fromkeys(BOTH, frozenset(FindingKind)),
        device_list=True,
        registry=True,
        registry_read=True,
        stations=frozenset(),
        pinned=None,
        all_speakers_read=True,
        bad_links=bad,
    )


def _step(
    findings: list[Finding],
    prior: dict[AlertKey, KeyState] | None = None,
    *,
    policy: AlertPolicy = SPEAKER,
    bad: frozenset[str] | None = None,
    recheck: bool = False,
) -> Folded:
    # A pass finds the link bad exactly when it has the finding, unless a test says otherwise.
    links = frozenset(each.subject for each in findings if each.kind is K.WIFI_LINK) if bad is None else bad
    step = confirm if recheck else fold
    return step(prior or {}, findings, _seen(links), now=NOW, policy=policy)


def _standing(finding: Finding, **changed: Any) -> KeyState:
    state = KeyState.first(finding, now=NOW - 600)
    fields: dict[str, Any] = {"alerted": True, "last_alert_at": NOW - 600, **changed}
    return replace(state, **fields)


def test_only_the_link_is_told_when_both_fall_due_at_once() -> None:
    folded = _step([_link(ONE), _down(ONE)])
    assert folded.alerts == (_key(K.WIFI_LINK, ONE),)
    held = folded.keys[_key(K.UNREACHABLE, ONE)]
    assert (held.due_at, held.streak) == (None, 1)


def test_a_link_told_before_still_holds_the_other_back() -> None:
    prior = {_key(K.WIFI_LINK, ONE): _standing(_link(ONE))}
    assert _step([_link(ONE), _down(ONE)], prior).alerts == ()


def test_it_holds_back_no_other_speaker_and_no_other_kind() -> None:
    wedged = Finding(K.WEDGED, ONE, "Kitchen", "d")
    folded = _step([_link(ONE), _down(TWO), wedged])
    assert set(folded.alerts) == {_key(K.WIFI_LINK, ONE), _key(K.UNREACHABLE, TWO), AlertKey.of(wedged)}


def test_an_alert_owed_from_before_still_goes_out() -> None:
    prior = {_key(K.UNREACHABLE, ONE): _standing(_down(ONE), alerted=False, last_alert_at=None, due_at=NOW - 600)}
    folded = _step([_link(ONE), _down(ONE)], prior)
    assert _key(K.UNREACHABLE, ONE) in folded.alerts


def test_once_the_link_is_back_and_the_speaker_is_not_it_is_told_at_once() -> None:
    first = _step([_link(ONE), _down(ONE)])
    keys = {key: state for key, state in first.keys.items() if key.kind is not K.WIFI_LINK}
    assert _step([_down(ONE)], keys).alerts == (_key(K.UNREACHABLE, ONE),)


@pytest.mark.parametrize("policy", [SPEAKER, SITE], ids=["speaker", "site"])
def test_a_link_this_pass_does_not_find_bad_holds_nothing_back(policy: AlertPolicy) -> None:
    prior = {_key(K.WIFI_LINK, ONE): _standing(_link(ONE))}
    folded = _step([_down(ONE)], prior, policy=policy)
    assert [key.kind for key in folded.alerts] == [K.UNREACHABLE]
    assert _key(K.WIFI_LINK, ONE) in folded.keys


@pytest.mark.parametrize(
    "changed",
    [{"cleared_at": NOW - 60}, {"alerted": False, "last_alert_at": None}],
    ids=["over", "not yet told"],
)
def test_a_link_alert_that_does_not_stand_holds_nothing_back(changed: dict[str, object]) -> None:
    prior = {_key(K.WIFI_LINK, ONE): _standing(_link(ONE), **changed)}
    assert _key(K.UNREACHABLE, ONE) in _step([_down(ONE)], prior, bad=BOTH).alerts


def test_switched_off_nothing_is_held_back() -> None:
    folded = _step([_link(ONE), _down(ONE)], policy=replace(SPEAKER, link_masks=False))
    assert set(folded.alerts) == {_key(K.WIFI_LINK, ONE), _key(K.UNREACHABLE, ONE)}


# --- one unreachable alert for the site ---------------------------------------------------------


def test_the_sites_alert_waits_when_the_links_say_it_all() -> None:
    folded = _step([_link(ONE), _down(ONE)], policy=SITE)
    assert folded.alerts == (_key(K.WIFI_LINK, ONE),)
    assert SITE_KEY not in folded.keys


def test_the_sites_alert_names_only_the_speakers_no_link_explains() -> None:
    folded = _step([_link(ONE), _down(ONE), _down(TWO)], policy=SITE)
    assert set(folded.alerts) == {_key(K.WIFI_LINK, ONE), SITE_KEY}
    assert "Bath" in folded.keys[SITE_KEY].detail
    assert "Kitchen" not in folded.keys[SITE_KEY].detail


def test_the_sites_alert_owed_from_before_still_goes_out() -> None:
    owed = KeyState(
        streak=1, first_seen_at=NOW - 600, last_seen_at=NOW - 600, subject_name="s", detail="d", due_at=NOW - 600
    )
    assert SITE_KEY in _step([_link(ONE), _down(ONE)], {SITE_KEY: owed}, policy=SITE).alerts


def test_a_recheck_leaves_a_site_key_it_does_not_judge_as_it_was() -> None:
    told = _standing(_down(ONE), detail="Kitchen, Bath (no answer)")
    prior = {SITE_KEY: told, _key(K.WIFI_LINK, ONE): _standing(_link(ONE))}
    folded = _step([_link(ONE), _down(ONE), _down(TWO)], prior, policy=SITE, recheck=True)
    assert folded.keys[SITE_KEY] == told


SLOW = replace(SITE, thresholds={**dict.fromkeys(FindingKind, 1), K.UNREACHABLE: 3}, confirm_hold_s=300)
TOLD_LINK = {_key(K.WIFI_LINK, ONE): _standing(_link(ONE))}


def test_a_covered_speaker_uses_up_no_threshold_of_another_one() -> None:
    counted = replace(KeyState.first(_down(ONE), now=NOW - 600), streak=9, confirm_at=NOW - 300)
    alone = _step([_link(ONE), _down(ONE)], {SITE_KEY: counted, **TOLD_LINK}, policy=SLOW)
    assert SITE_KEY not in alone.keys
    folded = _step([_link(ONE), _down(ONE), _down(TWO)], dict(alone.keys), policy=SLOW)
    assert folded.alerts == ()
    assert (folded.keys[SITE_KEY].streak, folded.keys[SITE_KEY].confirm_at) == (1, None)


def test_a_recheck_keeps_the_passes_counted_for_the_site_while_only_a_covered_speaker_is_away() -> None:
    counted = replace(KeyState.first(_down(TWO), now=NOW - 600), streak=2)
    folded = _step([_link(ONE), _down(ONE)], {SITE_KEY: counted, **TOLD_LINK}, policy=SLOW, recheck=True)
    assert folded.keys[SITE_KEY] == counted


def test_a_recheck_ends_a_hold_only_a_covered_speaker_kept() -> None:
    held = replace(KeyState.first(_down(ONE), now=NOW - 600), streak=3, confirm_at=NOW - 1)
    folded = _step([_link(ONE), _down(ONE)], {SITE_KEY: held, **TOLD_LINK}, policy=SLOW, recheck=True)
    assert (folded.alerts, SITE_KEY in folded.keys) == ((), False)


def test_a_site_alert_told_before_stands_while_only_covered_speakers_are_away() -> None:
    told = _standing(_down(TWO), detail="Bath (no answer)")
    folded = _step([_link(ONE), _down(ONE)], {SITE_KEY: told, **TOLD_LINK}, policy=SITE)
    assert folded.keys[SITE_KEY] == told
    assert folded.recoveries == ()


def test_an_owed_site_recovery_is_taken_back_while_a_covered_speaker_is_away() -> None:
    cleared = _standing(_down(TWO), streak=0, cleared_at=NOW - 300)
    folded = _step([_link(ONE), _down(ONE)], {SITE_KEY: cleared, **TOLD_LINK}, policy=SITE)
    assert (folded.alerts, folded.recoveries) == ((), ())
    assert (folded.keys[SITE_KEY].alerted, folded.keys[SITE_KEY].cleared_at) == (True, None)


def test_a_site_alert_owed_from_before_keeps_the_name_it_is_owed_for() -> None:
    owed = _standing(_down(TWO), alerted=False, last_alert_at=None, due_at=NOW - 600, detail="Bath (no answer)")
    folded = _step([_link(ONE), _down(ONE)], {SITE_KEY: owed, **TOLD_LINK}, policy=SITE)
    assert SITE_KEY in folded.alerts
    assert folded.keys[SITE_KEY] == owed


def test_a_site_alert_owed_from_before_names_the_covered_speaker_beside_a_new_one() -> None:
    owed = _standing(_down(ONE), alerted=False, last_alert_at=None, due_at=NOW - 600, detail="Kitchen (no answer)")
    folded = _step([_link(ONE), _down(ONE), _down(TWO)], {SITE_KEY: owed, **TOLD_LINK}, policy=SITE)
    assert folded.keys[SITE_KEY].detail.startswith("Bath, Kitchen (")


# --- who would hear of neither ------------------------------------------------------------------


def test_a_notifier_told_of_unreachable_but_not_of_links_is_named() -> None:
    everything = NotifierSwitches()
    no_links = NotifierSwitches(muted_kinds=frozenset({K.WIFI_LINK}))
    neither = NotifierSwitches(muted_kinds=frozenset({K.WIFI_LINK, K.UNREACHABLE}))
    silent = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.ALERTS})
    routing = MessageRouting(by_notifier={"a": everything, "b": no_links, "c": neither, "d": silent})
    assert routing.deaf_to_links() == ("b",)
