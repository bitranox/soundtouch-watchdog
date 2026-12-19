"""``[watchdog.alerts] unreachable_scope``: one unreachable streak per speaker, or one for the site.

``speaker`` (the default) keeps one streak, one alert and one cooldown per speaker. ``site`` keeps
ONE for the whole site, as the owner's preset guard does: a pass counts towards it when at least
one speaker is unreachable, whichever speaker that is, it clears on a pass that read every expected
speaker and found none unreachable, and one alert covers every speaker until its cooldown ends.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from soundtouch_watchdog.adapters.config.watchdog import AlertSettings, WatchdogSettings, alert_policy
from soundtouch_watchdog.domain.digest import DigestContext, compose_digest
from soundtouch_watchdog.domain.findings import SITE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.observe import Observed, observe
from soundtouch_watchdog.domain.policy import AlertPolicy, Folded, UnreachableScope, confirm, fold, mark_delivered
from soundtouch_watchdog.domain.readings import DeviceRef, ServiceReading, ServiceStatus, SiteReading, SpeakerReading
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Mapping

    from soundtouch_watchdog.domain.watch import KeyState

K = FindingKind
ONE, TWO = "F0F000000001", "F0F000000002"
DOWN_ONE = Finding(K.UNREACHABLE, ONE, "Kitchen", "timed out")
DOWN_TWO = Finding(K.UNREACHABLE, TWO, "Bathroom", "connection refused")
SITE_KEY = AlertKey(K.UNREACHABLE, SITE_SUBJECT)
COOLDOWN_S = 21_600

#: Both speakers were read, so an absent unreachable finding means every speaker answered.
READ_ALL = Observed(
    speakers={ONE: frozenset(K), TWO: frozenset(K)},
    device_list=True,
    registry=True,
    registry_read=True,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=True,
)
#: Speaker TWO was not read, so the pass cannot say that every speaker answered.
READ_ONE = Observed(
    speakers={ONE: frozenset(K)},
    device_list=True,
    registry=True,
    registry_read=True,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=False,
)


def _policy(scope: UnreachableScope, *, unreachable: int = 2, hold_s: int = 0) -> AlertPolicy:
    thresholds = dict.fromkeys(FindingKind, 1)
    thresholds[K.UNREACHABLE] = unreachable
    return AlertPolicy(thresholds=thresholds, cooldown_s=COOLDOWN_S, confirm_hold_s=hold_s, unreachable_scope=scope)


SITE = _policy(UnreachableScope.SITE)
SPEAKER = _policy(UnreachableScope.SPEAKER)


def _pass(
    keys: Mapping[AlertKey, KeyState],
    *findings: Finding,
    now: int,
    policy: AlertPolicy = SITE,
    observed: Observed = READ_ALL,
) -> Folded:
    return fold(keys, findings, observed, now=now, policy=policy)


def _delivered(folded: Folded, *, now: int) -> Mapping[AlertKey, KeyState]:
    return mark_delivered(folded, alerts=folded.alerts, recoveries=folded.recoveries, now=now)


# --- what a site streak counts --------------------------------------------------------------


def test_site_scope_files_every_unreachable_speaker_under_one_site_key() -> None:
    folded = _pass({}, DOWN_ONE, DOWN_TWO, now=100)
    assert list(folded.keys) == [SITE_KEY]
    assert folded.keys[SITE_KEY].streak == 1


def test_the_site_key_names_every_unreachable_speaker_and_what_each_one_did() -> None:
    state = _pass({}, DOWN_ONE, DOWN_TWO, now=100).keys[SITE_KEY]
    assert state.detail == "Bathroom, Kitchen (Bathroom: connection refused; Kitchen: timed out)"
    assert state.subject_name == "Speakers"


def test_a_site_streak_grows_while_a_different_speaker_is_the_unreachable_one() -> None:
    # The guard's rule: a reading with ANY speaker unreachable counts, so two speakers taking turns
    # make one streak. Per speaker, each streak is cleared by the pass the other one fails in.
    site = _pass(_pass({}, DOWN_ONE, now=100).keys, DOWN_TWO, now=200)
    assert site.alerts == (SITE_KEY,)
    per_speaker = _pass(_pass({}, DOWN_ONE, now=100, policy=SPEAKER).keys, DOWN_TWO, now=200, policy=SPEAKER)
    assert per_speaker.alerts == ()


def test_speaker_scope_keeps_one_key_per_speaker() -> None:
    folded = _pass({}, DOWN_ONE, DOWN_TWO, now=100, policy=SPEAKER)
    assert sorted(folded.keys) == [AlertKey(K.UNREACHABLE, ONE), AlertKey(K.UNREACHABLE, TWO)]


def test_site_scope_leaves_every_other_kind_keyed_by_its_own_subject() -> None:
    short = Finding(K.SHORT, ONE, "Kitchen", "button 3 missing")
    folded = _pass({}, short, DOWN_TWO, now=100)
    assert sorted(folded.keys) == sorted([AlertKey(K.SHORT, ONE), SITE_KEY])


# --- when the site key clears ----------------------------------------------------------------


def test_a_pass_that_read_every_speaker_and_found_none_unreachable_owes_the_site_recovery() -> None:
    alerted = _delivered(_pass(_pass({}, DOWN_ONE, now=100).keys, DOWN_ONE, now=200), now=200)
    back = _pass(alerted, now=300)
    assert back.recoveries == (SITE_KEY,)


def test_a_pass_that_did_not_read_every_speaker_holds_the_site_key() -> None:
    alerted = _delivered(_pass(_pass({}, DOWN_ONE, now=100).keys, DOWN_ONE, now=200), now=200)
    held = _pass(alerted, now=300, observed=READ_ONE)
    assert held.recoveries == ()
    assert held.keys[SITE_KEY] == alerted[SITE_KEY]


def test_an_episode_that_never_alerted_is_dropped_once_every_speaker_answers() -> None:
    started = _pass({}, DOWN_ONE, now=100, policy=_policy(UnreachableScope.SITE, unreachable=3))
    assert _pass(started.keys, now=200, policy=_policy(UnreachableScope.SITE, unreachable=3)).keys == {}


# --- one cooldown for the site ----------------------------------------------------------------


def test_another_speaker_going_away_inside_the_cooldown_sends_no_second_alert() -> None:
    alerted = _delivered(_pass(_pass({}, DOWN_ONE, now=100).keys, DOWN_ONE, now=200), now=200)
    recovered = _delivered(_pass(alerted, now=300), now=300)
    again = _pass(_pass(recovered, DOWN_TWO, now=400).keys, DOWN_TWO, now=500)
    assert again.alerts == ()
    later = _pass(again.keys, DOWN_TWO, now=200 + COOLDOWN_S)
    assert later.alerts == (SITE_KEY,)


def test_per_speaker_another_speaker_going_away_inside_the_cooldown_alerts_at_once() -> None:
    first = _pass(_pass({}, DOWN_ONE, now=100, policy=SPEAKER).keys, DOWN_ONE, now=200, policy=SPEAKER)
    alerted = _delivered(first, now=200)
    other = _pass(
        _pass(alerted, DOWN_ONE, DOWN_TWO, now=300, policy=SPEAKER).keys, DOWN_ONE, DOWN_TWO, now=400, policy=SPEAKER
    )
    assert other.alerts == (AlertKey(K.UNREACHABLE, TWO),)


# --- the confirm hold -------------------------------------------------------------------------


def test_a_held_site_alert_is_confirmed_by_a_recheck_that_finds_any_speaker_unreachable() -> None:
    policy = _policy(UnreachableScope.SITE, hold_s=300)
    held = _pass(_pass({}, DOWN_ONE, now=100, policy=policy).keys, DOWN_ONE, now=200, policy=policy)
    assert held.pending == (SITE_KEY,)
    confirmed = confirm(held.keys, (DOWN_TWO,), READ_ALL, now=500, policy=policy)
    assert confirmed.alerts == (SITE_KEY,)


def test_a_held_site_alert_is_not_sent_when_every_speaker_answers_the_recheck() -> None:
    policy = _policy(UnreachableScope.SITE, hold_s=300)
    held = _pass(_pass({}, DOWN_ONE, now=100, policy=policy).keys, DOWN_ONE, now=200, policy=policy)
    assert confirm(held.keys, (), READ_ALL, now=500, policy=policy).alerts == ()


# --- switching the scope ----------------------------------------------------------------------


def test_switching_to_site_drops_the_per_speaker_keys_without_a_recovery() -> None:
    first = _pass(_pass({}, DOWN_ONE, now=100, policy=SPEAKER).keys, DOWN_ONE, now=200, policy=SPEAKER)
    per_speaker = _delivered(first, now=200)
    switched = _pass(per_speaker, DOWN_ONE, now=300)
    assert list(switched.keys) == [SITE_KEY]
    assert switched.recoveries == ()


def test_switching_to_speaker_drops_the_site_key_without_a_recovery() -> None:
    site = _delivered(_pass(_pass({}, DOWN_ONE, now=100).keys, DOWN_ONE, now=200), now=200)
    switched = _pass(site, DOWN_ONE, now=300, policy=SPEAKER)
    assert list(switched.keys) == [AlertKey(K.UNREACHABLE, ONE)]
    assert switched.recoveries == ()


# --- what a pass can speak for -----------------------------------------------------------------


def _reading(device_id: str, ip: str) -> SpeakerReading:
    return SpeakerReading(DeviceRef(ip, device_id, device_id), reachable=False)


def test_a_pass_that_read_every_expected_speaker_covers_the_site_key() -> None:
    site = SiteReading(ServiceReading(ServiceStatus.UP), (_reading(ONE, "192.0.2.11"), _reading(TWO, "192.0.2.12")))
    observed = observe(site, expected=frozenset({ONE, TWO}), last_seen={}, stations_probed=False)
    assert observed.all_speakers_read
    assert observed.covers(SITE_KEY)


def test_a_pass_that_missed_an_expected_speaker_does_not_cover_the_site_key() -> None:
    site = SiteReading(ServiceReading(ServiceStatus.UP), (_reading(ONE, "192.0.2.11"),))
    observed = observe(site, expected=frozenset({ONE, TWO}), last_seen={}, stations_probed=False)
    assert not observed.covers(SITE_KEY)


def test_a_pass_with_no_expected_speaker_does_not_cover_the_site_key() -> None:
    observed = observe(
        SiteReading(ServiceReading(ServiceStatus.UP), ()), expected=frozenset(), last_seen={}, stations_probed=False
    )
    assert not observed.covers(SITE_KEY)


def test_the_site_subject_speaks_only_for_unreachable() -> None:
    assert not READ_ALL.covers(AlertKey(K.SHORT, SITE_SUBJECT))


# --- the message ------------------------------------------------------------------------------


def test_the_site_alert_is_told_in_the_site_group_not_under_an_unknown_account() -> None:
    folded = _pass(_pass({}, DOWN_ONE, now=100).keys, DOWN_ONE, DOWN_TWO, now=200)
    message = compose_digest(
        folded, DigestContext(site="home", accounts={ONE: "A1", TWO: "A1"}, account_ending_chars=4)
    )
    assert message is not None
    assert message.body.startswith("Site\n  unreachable\n    Speakers: Bathroom, Kitchen (")
    assert "Account not known" not in message.body


# --- the setting -----------------------------------------------------------------------------


def test_the_shipped_scope_is_speaker() -> None:
    assert WatchdogSettings().alerts.unreachable_scope is UnreachableScope.SPEAKER
    assert alert_policy(WatchdogSettings()).unreachable_scope is UnreachableScope.SPEAKER


def test_site_reaches_the_alert_policy() -> None:
    settings = WatchdogSettings(alerts=AlertSettings.model_validate({"unreachable_scope": "site"}))
    assert alert_policy(settings).unreachable_scope is UnreachableScope.SITE


@pytest.mark.parametrize("value", ["sites", "Site", "", "box"])
def test_any_other_scope_is_refused(value: str) -> None:
    with pytest.raises(ValidationError, match="unreachable_scope"):
        AlertSettings.model_validate({"unreachable_scope": value})
