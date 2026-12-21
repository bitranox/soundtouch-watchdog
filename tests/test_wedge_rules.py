"""The wedge repair's pure rules: what a read after the press shows, the window, the verdict.

Each table is a hand-written oracle over every member of the enum it covers, so a rule that
starts or stops applying to a result shows up as a row that no longer matches.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from soundtouch_watchdog.adapters.speaker.parse import parse_now_playing
from soundtouch_watchdog.domain.readings import RADIO_SOURCE, DeviceRef, NowPlaying, SpeakerInfo, SpeakerReading
from soundtouch_watchdog.domain.repair_types import RefusalReason
from soundtouch_watchdog.domain.wedge_repair import (
    AfterPress,
    WedgePolicy,
    WedgeRecord,
    WedgeResult,
    after_press,
    judge_wedge,
)

OWN = "F0F000000001"
MASTER = "F0F000000009"
DEVICE = DeviceRef("192.0.2.11", OWN, "Speaker 1")
INFO = SpeakerInfo(OWN, "Speaker 1", "1000001", "http://192.0.2.10:8000")
ANSWERS = SpeakerReading(DEVICE, reachable=True, info=INFO, radio_ready=True, playing=NowPlaying("STANDBY", OWN))
LIVE = WedgePolicy(enabled=True, dry_run=False, window_s=21_600, back_off_s=70, settle_s=5)
DRY = replace(LIVE, dry_run=True)
MIN_AGE_S = 70
GIVE_UP_S = 3600


#: What the read after the press showed, for the results that keep one.
AFTER = {
    WedgeResult.PRESSED: AfterPress.STANDBY,
    WedgeResult.WOKE: AfterPress.PLAYING,
    WedgeResult.HELD: AfterPress.STANDBY,
    WedgeResult.DID_NOT_HOLD: AfterPress.STILL_WEDGED,
    WedgeResult.NOT_VERIFIED: AfterPress.UNREAD,
}


def _record(result: WedgeResult, *, at: int = 0, reported: bool = False) -> WedgeRecord:
    after = AFTER.get(result)
    return WedgeRecord(at=at, name="Speaker 1", account="1000001", result=result, after=after, reported=reported)


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        pytest.param(None, AfterPress.UNREAD, id="no-read"),
        pytest.param(SpeakerReading(DEVICE, reachable=False), AfterPress.UNREAD, id="unreachable"),
        pytest.param(replace(ANSWERS, info=None), AfterPress.UNREAD, id="no-info"),
        pytest.param(replace(ANSWERS, playing=None), AfterPress.UNREAD, id="named-nothing"),
        pytest.param(replace(ANSWERS, playing=NowPlaying("", OWN)), AfterPress.UNREAD, id="no-source"),
        pytest.param(replace(ANSWERS, playing=NowPlaying("", MASTER)), AfterPress.UNREAD, id="no-source-other-id"),
        pytest.param(replace(ANSWERS, wedged=True, playing=None), AfterPress.STILL_WEDGED, id="event-in-wrong-state"),
        pytest.param(
            replace(ANSWERS, wedged=True, playing=NowPlaying("SETUP", OWN)), AfterPress.STILL_WEDGED, id="setup"
        ),
        pytest.param(ANSWERS, AfterPress.STANDBY, id="standby"),
        pytest.param(replace(ANSWERS, playing=NowPlaying(RADIO_SOURCE, OWN)), AfterPress.PLAYING, id="own-station"),
        pytest.param(replace(ANSWERS, playing=NowPlaying(RADIO_SOURCE, "")), AfterPress.PLAYING, id="radio-no-id"),
        pytest.param(replace(ANSWERS, playing=NowPlaying("AUX", OWN)), AfterPress.PLAYING, id="aux"),
        pytest.param(replace(ANSWERS, playing=NowPlaying(RADIO_SOURCE, MASTER)), AfterPress.ZONE, id="house-zone"),
        pytest.param(replace(ANSWERS, playing=NowPlaying("AUX", MASTER)), AfterPress.PLAYING, id="aux-other-id"),
    ],
)
def test_the_read_after_the_press_is_classified(reading: SpeakerReading | None, expected: AfterPress) -> None:
    assert after_press(reading) is expected


def test_a_now_playing_answer_without_a_source_reads_as_naming_nothing() -> None:
    # Through the real parse: a nowPlaying with no source attribute names nothing, so the read
    # after the press is unread, never playback that would latch the site.
    playing = parse_now_playing(f'<nowPlaying deviceID="{OWN}"/>'.encode())
    assert playing is not None
    assert after_press(replace(ANSWERS, playing=playing)) is AfterPress.UNREAD


def test_a_box_read_under_its_address_is_judged_by_its_own_id() -> None:
    # The device list can name a speaker by its address; /info then gives its own id.
    by_address = replace(ANSWERS, device=DeviceRef(DEVICE.ip, DEVICE.ip, DEVICE.ip))
    assert after_press(replace(by_address, playing=NowPlaying(RADIO_SOURCE, OWN))) is AfterPress.PLAYING


#: result: (latches, holds_alert, owes_report while unreported)
RULES = {
    WedgeResult.IN_PROGRESS: (False, False, False),
    WedgeResult.CLEARED: (False, False, False),
    WedgeResult.DRY_RUN: (False, False, True),
    WedgeResult.PRESS_FAILED: (False, False, True),
    WedgeResult.PRESSED: (False, True, False),
    WedgeResult.WOKE: (True, False, True),
    WedgeResult.HELD: (False, False, True),
    WedgeResult.DID_NOT_HOLD: (False, False, True),
    WedgeResult.NOT_VERIFIED: (False, False, True),
    WedgeResult.INTERRUPTED: (True, False, True),
}


def test_the_rules_table_covers_every_result() -> None:
    assert set(RULES) == set(WedgeResult)


#: The results after which a POWER key may have reached the speaker: only they are a pass's one repair.
MAY_HAVE_PRESSED = {
    WedgeResult.PRESSED,
    WedgeResult.WOKE,
    WedgeResult.HELD,
    WedgeResult.DID_NOT_HOLD,
    WedgeResult.NOT_VERIFIED,
    WedgeResult.INTERRUPTED,
}


@pytest.mark.parametrize("result", list(WedgeResult))
def test_only_a_step_that_may_have_sent_a_key_is_the_pass_s_repair(result: WedgeResult) -> None:
    assert _record(result).may_have_pressed is (result in MAY_HAVE_PRESSED)


@pytest.mark.parametrize(
    ("result", "reported", "age_s", "kept"),
    [
        pytest.param(WedgeResult.IN_PROGRESS, True, 10**7, True, id="not-ended"),
        pytest.param(WedgeResult.PRESSED, True, 10**7, True, id="not-judged"),
        pytest.param(WedgeResult.DRY_RUN, False, 10**7, True, id="report-owed"),
        pytest.param(WedgeResult.DID_NOT_HOLD, True, 10**7, True, id="holds-its-speaker"),
        pytest.param(WedgeResult.DRY_RUN, True, LIVE.window_s - 1, True, id="in-window"),
        pytest.param(WedgeResult.DRY_RUN, True, LIVE.window_s, False, id="dry-run-done"),
        pytest.param(WedgeResult.CLEARED, True, LIVE.window_s, False, id="cleared-done"),
        pytest.param(WedgeResult.HELD, True, LIVE.window_s, False, id="held-done"),
    ],
)
def test_a_wedge_record_is_kept_while_something_needs_it(
    result: WedgeResult, reported: bool, age_s: int, kept: bool
) -> None:
    record = _record(result, reported=reported)
    assert record.kept(now=age_s, window_s=LIVE.window_s) is kept


@pytest.mark.parametrize("result", list(WedgeResult))
def test_what_each_result_latches_holds_and_owes(result: WedgeResult) -> None:
    record = _record(result)
    assert (record.latches, record.holds_alert, record.owes_report) == RULES[result]
    assert not replace(record, reported=True).owes_report


#: result: does its window stand for a live press, and for a dry run, one judging age short of
#: ``window_s``. A step that sent no key holds its speaker back for one judging age only.
WINDOWED = {
    WedgeResult.IN_PROGRESS: (True, True),
    WedgeResult.CLEARED: (False, False),
    WedgeResult.DRY_RUN: (False, True),
    WedgeResult.PRESS_FAILED: (False, False),
    WedgeResult.PRESSED: (True, True),
    WedgeResult.WOKE: (True, True),
    WedgeResult.HELD: (True, True),
    WedgeResult.DID_NOT_HOLD: (True, True),
    WedgeResult.NOT_VERIFIED: (True, True),
    WedgeResult.INTERRUPTED: (True, True),
}


@pytest.mark.parametrize("result", list(WedgeResult))
def test_a_window_stands_for_what_may_have_pressed_or_sent_no_key(result: WedgeResult) -> None:
    record = _record(result, reported=True)
    inside = LIVE.window_s - 1
    live, dry = WINDOWED[result]
    assert (record.window_problem(OWN, now=inside, policy=LIVE) is not None) is live
    assert (record.window_problem(OWN, now=inside, policy=DRY) is not None) is dry


#: The results of a step that sent no key.
SENT_NO_KEY = [WedgeResult.CLEARED, WedgeResult.PRESS_FAILED]


@pytest.mark.parametrize("result", SENT_NO_KEY, ids=[r.value for r in SENT_NO_KEY])
@pytest.mark.parametrize("policy", [LIVE, DRY], ids=["live", "dry-run"])
def test_a_step_that_sent_no_key_holds_its_speaker_back_one_judging_age(
    result: WedgeResult, policy: WedgePolicy
) -> None:
    # A read that missed a really wedged speaker must not keep it unpressed for a whole window: it
    # is read for a press again once the step is one judging age old.
    record = _record(result, reported=True)
    inside = record.window_problem(OWN, now=LIVE.back_off_s - 1, policy=policy)
    assert inside is not None
    assert inside.reason is RefusalReason.IN_WINDOW
    assert record.window_problem(OWN, now=LIVE.back_off_s, policy=policy) is None


def test_a_dry_run_s_cleared_step_never_holds_back_a_live_press() -> None:
    cleared = _record(WedgeResult.CLEARED, reported=True)
    dry = replace(cleared, dry_reads=True)
    assert dry.window_problem(OWN, now=1, policy=LIVE) is None
    # It holds back the next dry run, as a live step's back-off does.
    assert dry.window_problem(OWN, now=1, policy=DRY) is not None
    assert cleared.window_problem(OWN, now=1, policy=DRY) is not None


@pytest.mark.parametrize("result", [r for r in WedgeResult if r is not WedgeResult.CLEARED])
def test_only_a_cleared_step_records_whether_its_reads_were_a_dry_run_s(result: WedgeResult) -> None:
    # A dry-run record is a dry run's by its result; no other step ran with a dry run's reads.
    with pytest.raises(ValueError, match="dry run"):
        replace(_record(result), dry_reads=True)


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        pytest.param(_record(WedgeResult.DRY_RUN), True, id="dry-run"),
        pytest.param(replace(_record(WedgeResult.CLEARED), dry_reads=True), True, id="cleared-dry"),
        pytest.param(_record(WedgeResult.CLEARED), False, id="cleared-live"),
        pytest.param(_record(WedgeResult.PRESS_FAILED), False, id="press-failed"),
    ],
)
def test_a_record_names_a_step_a_dry_run_ran(record: WedgeRecord, expected: bool) -> None:
    assert record.by_dry_run is expected


def test_a_window_ends_after_window_s() -> None:
    record = _record(WedgeResult.HELD, reported=True)
    assert record.window_problem(OWN, now=LIVE.window_s - 1, policy=LIVE) is not None
    assert record.window_problem(OWN, now=LIVE.window_s, policy=LIVE) is None


@pytest.mark.parametrize("result", [WedgeResult.IN_PROGRESS, WedgeResult.PRESSED])
def test_a_press_not_ended_or_not_judged_keeps_its_window_however_old(result: WedgeResult) -> None:
    # An in-progress record is a press that may be running: no caller may press its speaker again,
    # whatever order the pass runs its steps in.
    refusal = _record(result).window_problem(OWN, now=10 * LIVE.window_s, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.IN_WINDOW


def test_an_owed_report_refuses_once_the_window_ended() -> None:
    refusal = _record(WedgeResult.PRESS_FAILED).window_problem(OWN, now=LIVE.window_s, policy=LIVE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.REPORT_OWED


#: result: does a press that ended so hold its speaker until a person releases it with release-speaker
HOLDS = {
    WedgeResult.IN_PROGRESS: False,
    WedgeResult.CLEARED: False,
    WedgeResult.DRY_RUN: False,
    WedgeResult.PRESS_FAILED: False,
    WedgeResult.PRESSED: False,
    WedgeResult.WOKE: False,
    WedgeResult.HELD: False,
    WedgeResult.DID_NOT_HOLD: True,
    WedgeResult.NOT_VERIFIED: True,
    WedgeResult.INTERRUPTED: False,
}
NOT_CLEARED = [result for result, holds in HOLDS.items() if holds]


def test_the_holds_table_covers_every_result() -> None:
    assert set(HOLDS) == set(WedgeResult)


@pytest.mark.parametrize("result", list(WedgeResult))
def test_only_a_press_that_did_not_clear_holds_its_speaker(result: WedgeResult) -> None:
    # Long after any window and with its report taken: only a hold can still refuse it so.
    record = _record(result, reported=True)
    refusal = record.window_problem(OWN, now=10 * LIVE.window_s, policy=LIVE)
    held = refusal is not None and refusal.reason is RefusalReason.HELD_UNTIL_RELEASED
    assert (record.holds_speaker, held) == (HOLDS[result], HOLDS[result])


@pytest.mark.parametrize("result", NOT_CLEARED, ids=[r.value for r in NOT_CLEARED])
@pytest.mark.parametrize("policy", [LIVE, DRY], ids=["live", "dry-run"])
def test_a_press_that_did_not_clear_holds_its_speaker_however_old(result: WedgeResult, policy: WedgePolicy) -> None:
    refusal = _record(result, reported=True).window_problem(OWN, now=10 * LIVE.window_s, policy=policy)
    assert refusal is not None
    assert refusal.reason is RefusalReason.HELD_UNTIL_RELEASED
    assert refusal.detail.endswith("did not clear it; release-speaker releases it")


@pytest.mark.parametrize("result", NOT_CLEARED, ids=[r.value for r in NOT_CLEARED])
def test_a_released_speaker_waits_only_for_its_press_s_window(result: WedgeResult) -> None:
    released = replace(_record(result, reported=True), released=True)
    assert not released.holds_speaker
    inside = released.window_problem(OWN, now=LIVE.window_s - 1, policy=LIVE)
    assert inside is not None
    assert inside.reason is RefusalReason.IN_WINDOW
    assert released.window_problem(OWN, now=LIVE.window_s, policy=LIVE) is None


@pytest.mark.parametrize("result", [r for r in WedgeResult if not HOLDS[r]])
def test_only_a_press_that_held_its_speaker_is_ever_released(result: WedgeResult) -> None:
    with pytest.raises(ValueError, match="held no speaker"):
        replace(_record(result), released=True)


@pytest.mark.parametrize(
    ("reading", "age", "expected"),
    [
        pytest.param(ANSWERS, MIN_AGE_S - 1, WedgeResult.PRESSED, id="too-young"),
        pytest.param(ANSWERS, MIN_AGE_S, WedgeResult.HELD, id="held"),
        pytest.param(replace(ANSWERS, wedged=True), MIN_AGE_S, WedgeResult.DID_NOT_HOLD, id="still-wedged"),
        pytest.param(replace(ANSWERS, radio_ready=False), MIN_AGE_S, WedgeResult.PRESSED, id="radio-not-ready"),
        pytest.param(replace(ANSWERS, radio_ready=False), GIVE_UP_S, WedgeResult.NOT_VERIFIED, id="ready-never"),
        pytest.param(SpeakerReading(DEVICE, reachable=False), GIVE_UP_S - 1, WedgeResult.PRESSED, id="unread"),
        pytest.param(SpeakerReading(DEVICE, reachable=False), GIVE_UP_S, WedgeResult.NOT_VERIFIED, id="given-up"),
        pytest.param(None, GIVE_UP_S, WedgeResult.NOT_VERIFIED, id="not-read-given-up"),
        pytest.param(replace(ANSWERS, info=None), MIN_AGE_S, WedgeResult.PRESSED, id="no-info"),
        # The read right after the press saw standby, so the press worked: playback a later pass
        # reads is a person's (a station, the zone, AUX), and the press is judged as any other.
        pytest.param(
            replace(ANSWERS, playing=NowPlaying(RADIO_SOURCE, OWN)), MIN_AGE_S, WedgeResult.HELD, id="own-station"
        ),
        pytest.param(
            replace(ANSWERS, playing=NowPlaying(RADIO_SOURCE, MASTER)), MIN_AGE_S, WedgeResult.HELD, id="house-zone"
        ),
        pytest.param(
            replace(ANSWERS, radio_ready=False, playing=NowPlaying("AUX", OWN)),
            MIN_AGE_S,
            WedgeResult.PRESSED,
            id="aux",
        ),
        pytest.param(replace(ANSWERS, playing=None), MIN_AGE_S, WedgeResult.HELD, id="named-nothing-ready"),
    ],
)
def test_a_press_its_after_press_read_saw_in_standby_is_judged_by_a_later_reading(
    reading: SpeakerReading | None, age: int, expected: WedgeResult
) -> None:
    pressed = _record(WedgeResult.PRESSED, at=1000)
    assert pressed.after is AfterPress.STANDBY
    judged = judge_wedge(pressed, reading, now=1000 + age, min_age_s=MIN_AGE_S, give_up_after_s=GIVE_UP_S)
    assert judged.result is expected


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        pytest.param(replace(ANSWERS, playing=NowPlaying(RADIO_SOURCE, OWN)), WedgeResult.WOKE, id="own-station"),
        pytest.param(replace(ANSWERS, playing=NowPlaying(RADIO_SOURCE, MASTER)), WedgeResult.WOKE, id="house-zone"),
        pytest.param(replace(ANSWERS, radio_ready=False, playing=NowPlaying("AUX", OWN)), WedgeResult.WOKE, id="aux"),
        pytest.param(ANSWERS, WedgeResult.HELD, id="held"),
        pytest.param(replace(ANSWERS, playing=NowPlaying("", OWN)), WedgeResult.HELD, id="no-source"),
        pytest.param(replace(ANSWERS, wedged=True), WedgeResult.DID_NOT_HOLD, id="still-wedged"),
    ],
)
@pytest.mark.parametrize("after", [AfterPress.UNREAD, AfterPress.STILL_WEDGED], ids=["unread", "still-wedged-then"])
def test_a_press_its_after_press_read_did_not_decide_is_judged_woke_by_a_later_playing_reading(
    reading: SpeakerReading, expected: WedgeResult, after: AfterPress
) -> None:
    pressed = replace(_record(WedgeResult.PRESSED, at=1000), after=after)
    judged = judge_wedge(pressed, reading, now=1000 + MIN_AGE_S, min_age_s=MIN_AGE_S, give_up_after_s=GIVE_UP_S)
    assert judged.result is expected


@pytest.mark.parametrize("result", [r for r in WedgeResult if r is not WedgeResult.PRESSED])
def test_only_a_press_awaiting_its_verdict_is_judged(result: WedgeResult) -> None:
    record = _record(result)
    reading = replace(ANSWERS, wedged=True)
    assert judge_wedge(record, reading, now=GIVE_UP_S, min_age_s=MIN_AGE_S, give_up_after_s=GIVE_UP_S) == record
