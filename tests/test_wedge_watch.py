"""The count between the passes: when a speaker that reads wedged is stuck, and when its press is asked for."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult
from soundtouch_watchdog.domain.wedge_watch import Looked, WedgeWatch, WedgeWatchPolicy, lets_next_press_follow

POLICY = WedgeWatchPolicy(look_every_s=60, press_after_s=180)
A, B, C = "F0F000000001", "F0F000000002", "F0F000000003"


def _record(result: WedgeResult, after: AfterPress | None = None) -> WedgeRecord:
    return WedgeRecord(at=1, name="Speaker 1", account=None, result=result, after=after)


PRESSED = _record(WedgeResult.PRESSED, AfterPress.STANDBY)


def _look(watch: WedgeWatch, now: float, *wedged: str) -> Looked:
    watch.tried(now)
    return watch.looked(wedged, now, policy=POLICY)


def _asks(watch: WedgeWatch, now: float) -> frozenset[str]:
    return watch.ask(now, policy=POLICY)


def _stuck(*wedged: str) -> WedgeWatch:
    watch = WedgeWatch()
    for now in (0, 60, 120, 180):
        _look(watch, now, *wedged)
    return watch


def test_the_press_is_asked_for_once_the_speaker_read_wedged_for_the_whole_wait() -> None:
    watch = WedgeWatch()
    asked: list[frozenset[str]] = []
    for now in (0, 60, 120, 179, 180, 240, 300):
        _look(watch, now, A)
        asked.append(_asks(watch, now))
    none = frozenset[str]()
    assert asked == [none, none, none, none, frozenset({A}), none, none]


@pytest.mark.parametrize("between", [(), (B,)], ids=["no-answer-or-free", "another-is-wedged"])
def test_a_look_that_does_not_read_it_wedged_starts_the_count_anew(between: tuple[str, ...]) -> None:
    watch = WedgeWatch()
    for now in (0, 60, 120):
        _look(watch, now, A)
    assert _look(watch, 150, *between).ended == {A}
    for now in (180, 240, 300, 359):
        _look(watch, now, A)
        assert _asks(watch, now) == frozenset()
    _look(watch, 360, A)
    assert _asks(watch, 360) == {A}


def test_a_look_names_whose_stretch_began_and_whose_ended() -> None:
    watch = WedgeWatch()
    assert _look(watch, 0, A) == Looked(began=frozenset({A}), ended=frozenset())
    assert _look(watch, 60, A, B) == Looked(began=frozenset({B}), ended=frozenset())
    assert _look(watch, 120, B) == Looked(began=frozenset(), ended=frozenset({A}))


@pytest.mark.parametrize(("gap", "stuck"), [(180, True), (181, False)])
def test_two_readings_too_far_apart_are_no_stretch(gap: int, *, stuck: bool) -> None:
    watch = WedgeWatch()
    _look(watch, 0, A)
    assert (_look(watch, gap, A).began == {A}) is not stuck
    assert (_asks(watch, gap) == {A}) is stuck


def test_a_short_wait_still_bridges_a_pass_between_two_looks() -> None:
    short = WedgeWatchPolicy(look_every_s=60, press_after_s=60)
    assert short.longest_gap_s == 120
    assert POLICY.longest_gap_s == 180


def test_a_stretch_nobody_looked_at_for_long_is_no_longer_stuck() -> None:
    watch = _stuck(A)
    assert watch.stuck(180 + 180, policy=POLICY) == {A}
    assert watch.stuck(180 + 181, policy=POLICY) == frozenset()


def test_a_press_the_pass_refused_is_not_asked_for_again_until_the_speaker_was_free() -> None:
    watch = _stuck(A)
    assert _asks(watch, 180) == {A}
    watch.passed({}, regular=False)
    watch.passed({}, regular=True)
    _look(watch, 240, A)
    assert _asks(watch, 240) == frozenset()
    _look(watch, 300)
    for now in (360, 420, 480, 540):
        _look(watch, now, A)
    assert _asks(watch, 540) == {A}


def test_a_house_of_stuck_speakers_is_asked_for_one_press_at_a_time() -> None:
    watch = _stuck(A, B, C)
    assert _asks(watch, 180) == {A, B, C}
    watch.passed({A: PRESSED}, regular=False)
    _look(watch, 240, B, C)
    assert _asks(watch, 240) == {B, C}
    watch.passed({B: PRESSED}, regular=False)
    _look(watch, 300, C)
    assert _asks(watch, 300) == {C}
    watch.passed({C: PRESSED}, regular=False)
    _look(watch, 360)
    assert _asks(watch, 360) == frozenset()


def test_after_a_press_nobody_could_judge_the_others_wait_for_a_regular_pass() -> None:
    watch = _stuck(A, B)
    assert _asks(watch, 180) == {A, B}
    watch.passed({A: _record(WedgeResult.PRESSED, AfterPress.UNREAD)}, regular=False)
    _look(watch, 240, B)
    assert _asks(watch, 240) == frozenset()
    watch.passed({}, regular=False)
    assert _asks(watch, 240) == frozenset()
    watch.passed({}, regular=True)
    assert _asks(watch, 240) == {B}


def test_a_regular_pass_that_itself_pressed_undecided_makes_the_others_wait() -> None:
    watch = _stuck(A, B)
    watch.passed({A: _record(WedgeResult.PRESSED, AfterPress.STILL_WEDGED)}, regular=True)
    _look(watch, 240, A, B)
    assert _asks(watch, 240) == frozenset()


@pytest.mark.parametrize(
    ("record", "follows"),
    [
        (_record(WedgeResult.CLEARED), True),
        (_record(WedgeResult.DRY_RUN), True),
        (_record(WedgeResult.PRESS_FAILED), True),
        (PRESSED, True),
        (_record(WedgeResult.PRESSED, AfterPress.UNREAD), False),
        (_record(WedgeResult.PRESSED, AfterPress.STILL_WEDGED), False),
        (_record(WedgeResult.WOKE, AfterPress.PLAYING), False),
    ],
    ids=lambda value: value.result.value if isinstance(value, WedgeRecord) else "",
)
def test_only_a_step_that_sent_no_key_or_ended_in_standby_lets_the_next_follow(
    record: WedgeRecord, *, follows: bool
) -> None:
    assert lets_next_press_follow(record) is follows


def test_the_next_look_is_one_interval_after_the_last_try() -> None:
    watch = WedgeWatch()
    assert watch.wait_s(1000, policy=POLICY) == 0
    watch.tried(1000)
    assert watch.wait_s(1000, policy=POLICY) == 60
    assert watch.wait_s(1045, policy=POLICY) == 15
    assert watch.wait_s(1100, policy=POLICY) == 0
