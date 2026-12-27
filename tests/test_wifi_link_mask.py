"""An ``unreachable`` alert waits while a ``wifi-link`` alert already says why the speaker is gone."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from soundtouch_watchdog.domain.findings import SITE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, Folded, UnreachableScope, confirm, fold, masked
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


def _all_seen() -> Observed:
    return Observed(
        speakers=dict.fromkeys(BOTH, frozenset(FindingKind)),
        device_list=True,
        registry=True,
        registry_read=True,
        stations=frozenset(),
        pinned=None,
        all_speakers_read=True,
    )


def _step(
    findings: list[Finding],
    prior: dict[AlertKey, KeyState] | None = None,
    *,
    policy: AlertPolicy = SPEAKER,
    seen: frozenset[str] = BOTH,
    recheck: bool = False,
) -> Folded:
    known = prior or {}
    step = confirm if recheck else fold
    folded = step(known, findings, _all_seen(), now=NOW, policy=policy)
    return masked(folded, findings, prior=known, seen=seen, policy=policy)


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


def test_a_link_nothing_is_seen_of_any_more_holds_nothing_back() -> None:
    prior = {_key(K.WIFI_LINK, ONE): _standing(_link(ONE))}
    assert _step([_down(ONE)], prior, seen=frozenset()).alerts == (_key(K.UNREACHABLE, ONE),)


@pytest.mark.parametrize(
    "changed",
    [{"cleared_at": NOW - 60}, {"alerted": False, "last_alert_at": None}],
    ids=["over", "not yet told"],
)
def test_a_link_alert_that_does_not_stand_holds_nothing_back(changed: dict[str, object]) -> None:
    link = {_key(K.WIFI_LINK, ONE): _standing(_link(ONE), **changed)}
    down = _step([_down(ONE)])
    folded = replace(down, keys={**down.keys, **link})
    assert masked(folded, [_down(ONE)], prior={}, seen=BOTH, policy=SPEAKER) == folded


def test_switched_off_nothing_is_held_back() -> None:
    folded = _step([_link(ONE), _down(ONE)], policy=replace(SPEAKER, link_masks=False))
    assert set(folded.alerts) == {_key(K.WIFI_LINK, ONE), _key(K.UNREACHABLE, ONE)}


# --- one unreachable alert for the site ---------------------------------------------------------


def test_the_sites_alert_waits_when_the_links_say_it_all() -> None:
    folded = _step([_link(ONE), _down(ONE)], policy=SITE)
    assert folded.alerts == (_key(K.WIFI_LINK, ONE),)
    assert folded.keys[SITE_KEY].due_at is None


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


# --- who would hear of neither ------------------------------------------------------------------


def test_a_notifier_told_of_unreachable_but_not_of_links_is_named() -> None:
    everything = NotifierSwitches()
    no_links = NotifierSwitches(muted_kinds=frozenset({K.WIFI_LINK}))
    neither = NotifierSwitches(muted_kinds=frozenset({K.WIFI_LINK, K.UNREACHABLE}))
    silent = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.ALERTS})
    routing = MessageRouting(by_notifier={"a": everything, "b": no_links, "c": neither, "d": silent})
    assert routing.deaf_to_links() == ("b",)
