"""When a speaker's Wi-Fi link is bad, and which ``wifi-link`` keys a pass still judges."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from wifi_samples import HALL_2, HALL_5, at, check_failed, lost, reading, refused

from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.watch import AlertKey, KeyState
from soundtouch_watchdog.domain.wifi_link import (
    NO_LINKS,
    LinkPolicy,
    LinkView,
    LinkWindow,
    judged_links,
    link_findings,
    link_window,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.domain.wifi_report import Reading

NOON = at("12:00")
RULE = LinkPolicy(lost_minutes=20, back_minutes=10, interval_s=60)
ONE, TWO = "F0F000000001", "F0F000000002"


def _hour(*lost_ago: int, step: int = 60, without: tuple[int, ...] = ()) -> list[Reading]:
    """The hour up to noon, with the samples lost that many steps ago, and some not there at all."""
    count = 3600 // step
    return [
        lost(NOON - ago * step) if ago in lost_ago else reading(NOON - ago * step)
        for ago in reversed(range(count))
        if ago not in without
    ]


def _window(readings: list[Reading], *, now: int = NOON, rule: LinkPolicy = RULE) -> LinkWindow:
    return link_window(readings, now=now, policy=rule)


# --- the hour -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("count", "bad"), [(20, False), (21, True)])
def test_a_link_is_bad_from_one_lost_minute_past_the_limit(count: int, bad: bool) -> None:
    window = _window(_hour(*range(count)))
    assert (window.lost, window.bad(RULE), window.good(RULE)) == (count, bad, not bad)


@pytest.mark.parametrize(("newest_lost", "back"), [(9, False), (10, True)])
def test_ten_good_minutes_in_a_row_end_it_whatever_the_hour_lost(newest_lost: int, back: bool) -> None:
    window = _window(_hour(*range(newest_lost, newest_lost + 30)))
    assert (window.lost, window.back) == (30, back)
    assert (window.bad(RULE), window.good(RULE)) == (not back, back)


def test_a_minute_without_a_sample_does_not_count_as_a_good_one() -> None:
    window = _window(_hour(*range(20, 45), without=(3,)))
    assert (window.back, window.bad(RULE)) == (False, True)


def test_the_running_minute_may_still_be_missing() -> None:
    window = _window(_hour(*range(20, 45), without=(0,)), now=NOON + 30)
    assert window.back
    assert window.missing == 1


@pytest.mark.parametrize("made", [refused, check_failed])
def test_a_login_that_failed_says_nothing_about_the_link(made: Callable[[int], Reading]) -> None:
    window = _window([made(NOON - ago * 60) for ago in reversed(range(60))])
    assert (window.lost, window.informative, window.missing) == (0, 0, 60)
    assert not window.bad(RULE)
    assert not window.good(RULE)


def test_an_hour_with_too_many_unknown_minutes_is_neither_bad_nor_good() -> None:
    window = _window(_hour(*range(15), without=tuple(range(15, 21))))
    assert (window.lost, window.missing) == (15, 6)
    assert not window.bad(RULE)
    assert not window.good(RULE)


def test_samples_outside_the_hour_or_off_the_grid_are_left_out() -> None:
    odd = [lost(NOON - 3600 - 60 * n) for n in range(30, 0, -1)]
    odd += [lost(NOON - 60 * n + 7) for n in range(40, 0, -1)]
    window = _window([*odd, *_hour(), lost(NOON + 60)])
    assert (window.lost, window.informative, window.missing) == (0, 60, 0)


@pytest.mark.parametrize(("count", "bad"), [(4, False), (5, True)])
def test_the_limit_is_in_minutes_at_every_interval(count: int, bad: bool) -> None:
    rule = replace(RULE, interval_s=300)
    window = _window(_hour(*range(count), step=300), rule=rule)
    assert (window.lost, window.bad(rule)) == (count, bad)


@pytest.mark.parametrize(("step", "count", "bad"), [(1800, 1, False), (1800, 2, True), (3600, 1, False)])
def test_one_lost_sample_is_never_a_bad_link(step: int, count: int, bad: bool) -> None:
    rule = replace(RULE, interval_s=step)
    window = _window(_hour(*range(count), step=step), rule=rule)
    assert (window.lost, window.bad(rule), window.good(rule)) == (count, bad, not bad)


def test_the_minutes_back_are_rounded_up_to_whole_samples() -> None:
    assert replace(RULE, interval_s=300, back_minutes=11).back_samples == 3


def test_the_newest_radio_a_sample_named_is_the_one_shown() -> None:
    hour = [reading(NOON - 120, link=HALL_5), reading(NOON - 60, link=HALL_2), lost(NOON)]
    window = _window(hour)
    assert window.link == HALL_2.key
    assert window.detail == f"1 of 3 Wi-Fi checks failed in the last hour (access point {HALL_2.key})"
    assert _window([lost(NOON)]).detail == "1 of 1 Wi-Fi checks failed in the last hour"


@pytest.mark.parametrize("ts", [NOON - 3660, NOON - 53, NOON + 60], ids=["too old", "off the grid", "to come"])
def test_a_radio_named_outside_the_judged_minutes_is_not_shown(ts: int) -> None:
    assert _window([reading(ts), lost(NOON)]).link is None


@pytest.mark.parametrize(
    "changed",
    [
        {"interval_s": 0},
        {"interval_s": 7},
        {"lost_minutes": 0},
        {"lost_minutes": 60},
        {"back_minutes": 0},
        {"back_minutes": 60},
    ],
)
def test_a_rule_no_hour_could_meet_is_refused(changed: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="must"):
        replace(RULE, **changed)


# --- the findings -------------------------------------------------------------------------------

BAD = LinkWindow(lost=30, informative=60, missing=0, back=False)
FINE = LinkWindow(lost=0, informative=60, missing=0, back=True)
BLIND = LinkWindow(lost=0, informative=0, missing=60, back=False)


def test_each_bad_link_is_one_finding_under_the_speakers_name() -> None:
    view = LinkView(windows={TWO: BAD, "F0F000000003": FINE, ONE: BAD})
    found = link_findings(view, {ONE: "Kitchen"}, policy=RULE)
    assert [(f.kind, f.subject, f.subject_name) for f in found] == [
        (FindingKind.WIFI_LINK, ONE, "Kitchen"),
        (FindingKind.WIFI_LINK, TWO, TWO),
    ]


def test_samples_that_could_not_be_read_say_nothing() -> None:
    assert link_findings(NO_LINKS, {}, policy=RULE) == ()
    assert (NO_LINKS.good(RULE), NO_LINKS.bad(RULE), NO_LINKS.of({ONE})) == (frozenset(), frozenset(), NO_LINKS)


def test_only_a_link_past_the_limit_is_bad() -> None:
    assert LinkView(windows={ONE: BAD, TWO: BLIND}).bad(RULE) == {ONE}


# --- which keys are still judged ----------------------------------------------------------------


def _key(subject: str, kind: FindingKind = FindingKind.WIFI_LINK) -> tuple[AlertKey, KeyState]:
    finding = Finding(kind, subject, "Kitchen", "d")
    return AlertKey.of(finding), replace(KeyState.first(finding, now=NOON), alerted=True)


LINK, LINK_STATE = _key(ONE)
DOWN, DOWN_STATE = _key(ONE, FindingKind.UNREACHABLE)
KEYS = {LINK: LINK_STATE, DOWN: DOWN_STATE}


def _judged(
    view: LinkView,
    *,
    policy: LinkPolicy | None = RULE,
    wired: frozenset[str] = frozenset(),
    keys: dict[AlertKey, KeyState] = KEYS,
) -> set[AlertKey]:
    return set(judged_links(keys, view, {ONE: "Kitchen"}, policy=policy, wired=wired))


def test_a_key_of_a_sampled_speaker_stays() -> None:
    assert _judged(LinkView(windows={ONE: BAD})) == {LINK, DOWN}


def test_with_sampling_off_its_keys_go_and_no_other() -> None:
    assert _judged(NO_LINKS, policy=None) == {DOWN}


@pytest.mark.parametrize("named", ["Kitchen", ONE])
def test_an_excluded_speakers_key_goes(named: str) -> None:
    assert _judged(NO_LINKS, policy=replace(RULE, exclude=frozenset({named}))) == {DOWN}


def test_a_speaker_no_longer_in_the_set_loses_its_key() -> None:
    assert _judged(LinkView(windows={TWO: FINE})) == {DOWN}


@pytest.mark.parametrize(("alerted", "kept"), [(True, {LINK}), (False, set[AlertKey]())])
def test_a_speaker_missing_from_one_list_keeps_only_an_alert_that_was_sent(alerted: bool, kept: set[AlertKey]) -> None:
    view = LinkView(windows={ONE: BAD, TWO: FINE}).of({TWO})
    assert _judged(view, keys={LINK: replace(LINK_STATE, alerted=alerted)}) == kept


def test_samples_that_could_not_be_read_drop_no_key() -> None:
    assert _judged(NO_LINKS) == {LINK, DOWN}


def test_a_speaker_now_on_a_cable_keeps_its_key_for_the_recovery() -> None:
    assert _judged(LinkView(windows={}), wired=frozenset({ONE})) == {LINK, DOWN}


def test_a_recovery_still_owed_keeps_its_key() -> None:
    owed = {LINK: replace(LINK_STATE, cleared_at=NOON)}
    assert _judged(LinkView(windows={}), keys=owed) == {LINK}
