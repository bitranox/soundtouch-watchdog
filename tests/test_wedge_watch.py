"""The count between the passes: when a speaker that reads wedged is stuck, and when its press is asked for."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult
from soundtouch_watchdog.domain.wedge_watch import Looked, WedgeWatch, WedgeWatchPolicy

POLICY = WedgeWatchPolicy(look_every_s=60, press_after_s=180)
A, B, C = "F0F000000001", "F0F000000002", "F0F000000003"


def _record(result: WedgeResult, after: AfterPress | None = None) -> WedgeRecord:
    return WedgeRecord(at=1, name="Speaker 1", account=None, result=result, after=after)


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


@pytest.mark.parametrize(("gap", "stuck"), [(360, True), (361, False)])
def test_two_readings_too_far_apart_are_no_stretch(gap: int, *, stuck: bool) -> None:
    watch = WedgeWatch()
    _look(watch, 0, A)
    assert (_look(watch, gap, A).began == {A}) is not stuck
    assert (_asks(watch, gap) == {A}) is stuck


@pytest.mark.parametrize("press_after_s", [60, 180, 3600])
def test_the_gap_two_readings_may_have_does_not_grow_with_the_wait(press_after_s: int) -> None:
    assert WedgeWatchPolicy(look_every_s=60, press_after_s=press_after_s).longest_gap_s == 360


@pytest.mark.parametrize(("look_every_s", "gap"), [(10, 310), (150, 450), (600, 1800)])
def test_the_longest_gap_leaves_room_for_a_slow_pass_at_every_look_interval(look_every_s: int, gap: int) -> None:
    assert WedgeWatchPolicy(look_every_s=look_every_s, press_after_s=900).longest_gap_s == gap


def test_a_stretch_nobody_looked_at_for_long_is_no_longer_stuck() -> None:
    watch = _stuck(A)
    assert watch.stuck(180 + 360, policy=POLICY) == {A}
    assert watch.stuck(180 + 361, policy=POLICY) == frozenset()


def test_a_press_the_pass_refused_is_not_asked_for_again_until_the_speaker_was_free() -> None:
    watch = _stuck(A)
    assert _asks(watch, 180) == {A}
    watch.passed((), press_unjudged=False)
    _look(watch, 240, A)
    assert _asks(watch, 240) == frozenset()
    _look(watch, 300)
    for now in (360, 420, 480, 540):
        _look(watch, now, A)
    assert _asks(watch, 540) == {A}


def test_a_house_of_stuck_speakers_is_asked_for_one_press_at_a_time() -> None:
    watch = _stuck(A, B, C)
    assert _asks(watch, 180) == {A, B, C}
    watch.passed({A}, press_unjudged=False)
    _look(watch, 240, B, C)
    assert _asks(watch, 240) == {B, C}
    watch.passed({B}, press_unjudged=False)
    _look(watch, 300, C)
    assert _asks(watch, 300) == {C}
    watch.passed({C}, press_unjudged=False)
    _look(watch, 360)
    assert _asks(watch, 360) == frozenset()


def test_after_a_press_nobody_could_judge_the_others_wait_until_a_pass_judged_it() -> None:
    watch = _stuck(A, B)
    assert _asks(watch, 180) == {A, B}
    watch.passed({A}, press_unjudged=True)
    _look(watch, 240, B)
    assert _asks(watch, 240) == frozenset()
    watch.passed((), press_unjudged=True)
    assert _asks(watch, 240) == frozenset()
    watch.passed((), press_unjudged=False)
    assert _asks(watch, 240) == {B}


def test_two_speakers_that_refuse_the_key_do_not_keep_each_other_asked_for() -> None:
    watch = _stuck(A, B)
    assert _asks(watch, 180) == {A, B}
    watch.passed({A}, press_unjudged=False)
    _look(watch, 240, A, B)
    assert _asks(watch, 240) == {B}
    watch.passed({B}, press_unjudged=False)
    _look(watch, 300, A, B)
    assert _asks(watch, 300) == frozenset()


def test_a_speaker_stuck_again_after_it_was_free_is_asked_for_although_a_pass_tried_it() -> None:
    watch = _stuck(A, B)
    assert _asks(watch, 180) == {A, B}
    watch.passed({A}, press_unjudged=False)
    _look(watch, 240, B)
    for now in (300, 360, 420, 480):
        _look(watch, now, A, B)
    assert _asks(watch, 480) == {A, B}
    # The try before it was free is forgotten: the pass that takes B leaves A asked for.
    watch.passed({B}, press_unjudged=False)
    _look(watch, 540, A, B)
    assert _asks(watch, 540) == {A}


def test_a_pass_that_failed_is_asked_for_once_more_and_then_left_to_the_regular_ones() -> None:
    watch = _stuck(A)
    assert _asks(watch, 180) == {A}
    watch.pass_failed()
    _look(watch, 240, A)
    assert _asks(watch, 240) == {A}
    watch.pass_failed()
    _look(watch, 300, A)
    assert _asks(watch, 300) == frozenset()


def test_a_completed_pass_allows_the_next_failed_one_its_second_try() -> None:
    watch = _stuck(A)
    assert _asks(watch, 180) == {A}
    watch.pass_failed()
    assert _asks(watch, 180) == {A}
    watch.passed((), press_unjudged=False)
    _look(watch, 240)
    for now in (300, 360, 420, 480):
        _look(watch, now, A)
    assert _asks(watch, 480) == {A}
    watch.pass_failed()
    assert _asks(watch, 480) == {A}


def test_a_failed_pass_does_not_ask_again_for_one_an_earlier_pass_tried() -> None:
    watch = _stuck(A, B)
    assert _asks(watch, 180) == {A, B}
    watch.passed({A}, press_unjudged=False)
    _look(watch, 240, A, B)
    assert _asks(watch, 240) == {B}
    watch.pass_failed()
    assert _asks(watch, 240) == {B}


@pytest.mark.parametrize(
    ("record", "unjudged"),
    [
        (_record(WedgeResult.CLEARED), False),
        (_record(WedgeResult.DRY_RUN), False),
        (_record(WedgeResult.PRESS_FAILED), False),
        (_record(WedgeResult.PRESSED, AfterPress.STANDBY), False),
        (_record(WedgeResult.PRESSED, AfterPress.UNREAD), True),
        (_record(WedgeResult.PRESSED, AfterPress.STILL_WEDGED), True),
        (_record(WedgeResult.HELD, AfterPress.STILL_WEDGED), False),
        (_record(WedgeResult.WOKE, AfterPress.PLAYING), False),
    ],
    ids=lambda value: value.result.value if isinstance(value, WedgeRecord) else "",
)
def test_only_a_press_whose_read_did_not_decide_it_is_unjudged(record: WedgeRecord, *, unjudged: bool) -> None:
    assert record.unjudged is unjudged


def test_the_next_look_is_one_interval_after_the_last_try() -> None:
    watch = WedgeWatch()
    assert watch.wait_s(1000, policy=POLICY) == 0
    watch.tried(1000)
    assert watch.wait_s(1000, policy=POLICY) == 60
    assert watch.wait_s(1045, policy=POLICY) == 15
    assert watch.wait_s(1100, policy=POLICY) == 0
