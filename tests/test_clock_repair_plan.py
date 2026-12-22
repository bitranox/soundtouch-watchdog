"""Planning a clock repair: who is a candidate, every refusal in order, and how an attempt is judged."""

from __future__ import annotations

from dataclasses import replace

import pytest

from soundtouch_watchdog.domain.ahead_note import AheadNote
from soundtouch_watchdog.domain.clock_repair import (
    ClockPlan,
    ClockReading,
    ClockRepairPolicy,
    ClockRepairRecord,
    ClockRepairResult,
    ClockSetAttempt,
    ahead_times_noted,
    clock_candidates,
    interrupt_stale,
    judge_budget_stop,
    judge_clock,
    kept_records,
    plan_clock_repair,
    precondition,
    quiet_repeat,
)
from soundtouch_watchdog.domain.clock_report import RepairKey, mark_reported
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.repair_types import Refusal, RefusalReason
from soundtouch_watchdog.domain.shell import RunEnd

NOW = 1_790_519_117
WINDOW = 21_600
TOLERANCE = 120
FINDING = Finding(
    FindingKind.CLOCK_RESET, "F0F000000001", "Speaker 1", "speaker clock is -1000.0 h from the watchdog's"
)
READING = ClockReading(epoch=NOW - 3_600_000, read_at=NOW)
POLICY = ClockRepairPolicy(
    enabled=True, dry_run=False, kinds=frozenset({FindingKind.CLOCK_RESET}), window_s=WINDOW, tolerance_s=TOLERANCE
)
DRY_RUN_POLICY = replace(POLICY, dry_run=True)
DISABLED_POLICY = replace(POLICY, enabled=False)
ACCOUNT_ONLY_POLICY = replace(POLICY, kinds=frozenset({FindingKind.ACCOUNT_SHORT}))


def _record(result: ClockRepairResult, *, at: int, reported: bool = False) -> ClockRepairRecord:
    return ClockRepairRecord(
        at=at, result=result, clock_before=None, source=None, clock_after=None, detail="x", reported=reported
    )


def _plan(
    *, record: ClockRepairRecord | None = None, policy: ClockRepairPolicy = POLICY, finding: Finding = FINDING
) -> ClockPlan | Refusal:
    return plan_clock_repair(finding, READING, record=record, policy=policy, now=NOW)


def _reason(result: ClockPlan | Refusal) -> RefusalReason:
    assert isinstance(result, Refusal), result
    assert result.subject == FINDING.subject
    assert result.detail
    return result.reason


def test_every_clock_reset_of_the_pass_is_a_candidate() -> None:
    other = Finding(FindingKind.CLOCK_RESET, "F0F000000000", "Speaker 0", "d")
    noise = Finding(FindingKind.WEDGED, "F0F000000002", "Speaker 2", "d")
    assert clock_candidates([FINDING, noise, other]) == [other, FINDING]


def test_a_clock_reset_is_planned_with_its_finding_and_reading() -> None:
    plan = _plan()
    assert isinstance(plan, ClockPlan)
    assert (plan.finding, plan.dry_run, plan.clock_before) == (FINDING, False, READING)


def test_a_dry_run_is_planned_and_marked() -> None:
    plan = _plan(policy=DRY_RUN_POLICY)
    assert isinstance(plan, ClockPlan)
    assert plan.dry_run


@pytest.mark.parametrize(
    ("policy", "record", "reason"),
    [
        (DISABLED_POLICY, None, RefusalReason.DISABLED),
        # Disabled is judged before the kind, which is judged before the window.
        (
            replace(DISABLED_POLICY, kinds=frozenset()),
            _record(ClockRepairResult.HELD, at=NOW),
            RefusalReason.DISABLED,
        ),
        (
            ACCOUNT_ONLY_POLICY,
            _record(ClockRepairResult.HELD, at=NOW),
            RefusalReason.KIND_NOT_ENABLED,
        ),
        (POLICY, _record(ClockRepairResult.HELD, at=NOW - WINDOW + 1), RefusalReason.IN_WINDOW),
        (POLICY, _record(ClockRepairResult.DRY_RUN, at=NOW - WINDOW + 1), RefusalReason.IN_WINDOW),
        (POLICY, _record(ClockRepairResult.INTERRUPTED, at=NOW - WINDOW + 1), RefusalReason.IN_WINDOW),
        # An owed report is judged last: the switches first, then the window, so report-owed names
        # a speaker that only the owed report holds back.
        (
            DISABLED_POLICY,
            _record(ClockRepairResult.HELD, at=NOW - WINDOW),
            RefusalReason.DISABLED,
        ),
        (
            ACCOUNT_ONLY_POLICY,
            _record(ClockRepairResult.HELD, at=NOW - WINDOW),
            RefusalReason.KIND_NOT_ENABLED,
        ),
        (POLICY, _record(ClockRepairResult.HELD, at=NOW - WINDOW + 1, reported=True), RefusalReason.IN_WINDOW),
        (POLICY, _record(ClockRepairResult.HELD, at=NOW - WINDOW), RefusalReason.REPORT_OWED),
    ],
)
def test_each_refusal_in_order(
    policy: ClockRepairPolicy, record: ClockRepairRecord | None, reason: RefusalReason
) -> None:
    assert _reason(_plan(record=record, policy=policy)) is reason


def test_the_window_ends_exactly_at_window_s() -> None:
    assert isinstance(_plan(record=_record(ClockRepairResult.HELD, at=NOW - WINDOW, reported=True)), ClockPlan)


def test_a_not_connected_record_starts_no_window() -> None:
    assert isinstance(_plan(record=_record(ClockRepairResult.NOT_CONNECTED, at=NOW, reported=True)), ClockPlan)


#: Every result whose attempt starts the speaker's window: all but ``not-connected`` (ssh never got
#: in) and ``in-progress`` (its step may still be running; the next pass makes it ``interrupted``).
WINDOWED = [
    result
    for result in ClockRepairResult
    if result not in {ClockRepairResult.NOT_CONNECTED, ClockRepairResult.IN_PROGRESS}
]


@pytest.mark.parametrize("result", WINDOWED, ids=[result.value for result in WINDOWED])
def test_every_result_but_not_connected_holds_the_speaker_for_its_whole_window(result: ClockRepairResult) -> None:
    # Reported, so only the window can hold the speaker back: inside it one second before its end,
    # free again at its end.
    assert _reason(_plan(record=_record(result, at=NOW - WINDOW + 1, reported=True))) is RefusalReason.IN_WINDOW
    assert isinstance(_plan(record=_record(result, at=NOW - WINDOW, reported=True)), ClockPlan)


#: Every result a report is made of: all but ``in-progress``, which belongs to a step still running.
REPORTABLE = [result for result in ClockRepairResult if result is not ClockRepairResult.IN_PROGRESS]


@pytest.mark.parametrize("result", REPORTABLE, ids=[result.value for result in REPORTABLE])
def test_a_speaker_whose_last_report_is_owed_is_not_tried_until_it_is_reported(result: ClockRepairResult) -> None:
    # Past the window (or with none), so only the owed report can hold the speaker back.
    owed = _record(result, at=NOW - WINDOW)
    assert _reason(_plan(record=owed)) is RefusalReason.REPORT_OWED
    assert isinstance(_plan(record=replace(owed, reported=True)), ClockPlan)


def test_an_owed_dry_run_holds_back_the_next_dry_run() -> None:
    dry = DRY_RUN_POLICY
    owed = _record(ClockRepairResult.DRY_RUN, at=NOW - WINDOW)
    assert _reason(_plan(record=owed, policy=dry)) is RefusalReason.REPORT_OWED
    assert isinstance(_plan(record=replace(owed, reported=True), policy=dry), ClockPlan)


def test_an_in_progress_record_never_holds_a_speaker_for_its_report() -> None:
    # It is never reported (its step may still run), so a hold on it could never lift; the next
    # pass turns it into an interrupted record, which is reported and then lifts the hold.
    stuck = _record(ClockRepairResult.IN_PROGRESS, at=NOW - WINDOW)
    assert isinstance(_plan(record=stuck), ClockPlan)


def test_a_killed_step_is_held_until_its_interrupted_report_is_delivered() -> None:
    interrupted = interrupt_stale({"a": _record(ClockRepairResult.IN_PROGRESS, at=NOW - WINDOW)})
    assert _reason(_plan(record=interrupted["a"])) is RefusalReason.REPORT_OWED
    delivered = mark_reported(interrupted, [RepairKey("a", NOW - WINDOW)])
    assert isinstance(_plan(record=delivered["a"]), ClockPlan)


def test_a_clock_already_right_on_the_re_read_is_state_moved() -> None:
    plan = _plan()
    assert isinstance(plan, ClockPlan)
    refusal = precondition(plan, ClockReading(epoch=NOW - TOLERANCE, read_at=NOW), tolerance_s=TOLERANCE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.STATE_MOVED
    outside = precondition(plan, ClockReading(epoch=NOW - TOLERANCE - 1, read_at=NOW), tolerance_s=TOLERANCE)
    assert outside is None


def test_an_unread_re_read_is_not_answering() -> None:
    plan = _plan()
    assert isinstance(plan, ClockPlan)
    refusal = precondition(plan, ClockReading(epoch=None, read_at=NOW), tolerance_s=TOLERANCE)
    assert refusal is not None
    assert refusal.reason is RefusalReason.NOT_ANSWERING


def _ok(source: str = "a") -> ClockSetAttempt:
    return ClockSetAttempt(source, 0, "set")


def _rc(code: int, source: str = "b", *, end: RunEnd = RunEnd.EXITED) -> ClockSetAttempt:
    return ClockSetAttempt(source, code, "failed", end=end)


# How the local side ended a call, each with the exit code the runner reports beside it.
TIMED_OUT = _rc(124, end=RunEnd.TIMED_OUT)
OVER_CAP = _rc(125, end=RunEnd.OVER_CAP)
NOT_STARTABLE = _rc(126, end=RunEnd.NOT_STARTABLE)
NOT_FOUND = _rc(127, end=RunEnd.NOT_FOUND)
# ssh never started: the call's time went waiting for another speaker's first contact.
NOT_STARTED = _rc(124, end=RunEnd.NOT_STARTED)


RIGHT = ClockReading(epoch=NOW + TOLERANCE, read_at=NOW)
WRONG = ClockReading(epoch=NOW + TOLERANCE + 1, read_at=NOW)
UNREAD = ClockReading(epoch=None, read_at=NOW)


@pytest.mark.parametrize(
    ("attempts", "verify", "expected"),
    [
        ([_ok()], RIGHT, ClockRepairResult.HELD),
        ([_rc(1), _ok()], RIGHT, ClockRepairResult.HELD),
        ([_ok()], WRONG, ClockRepairResult.DID_NOT_HOLD),
        ([_ok()], UNREAD, ClockRepairResult.NOT_VERIFIED),
        ([_rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
        ([_rc(255), _rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
        ([_rc(255), TIMED_OUT], RIGHT, ClockRepairResult.NOT_CONNECTED),
        ([_rc(255)], UNREAD, ClockRepairResult.NOT_CONNECTED),
        ([NOT_STARTABLE, NOT_STARTABLE], RIGHT, ClockRepairResult.NOT_CONNECTED),
        ([NOT_FOUND, NOT_FOUND], RIGHT, ClockRepairResult.NOT_CONNECTED),
        ([NOT_STARTABLE, _rc(255)], RIGHT, ClockRepairResult.NOT_CONNECTED),
        ([NOT_FOUND, _rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
        # Output past the cap comes from a session that got in: ssh's own messages are a few lines.
        ([OVER_CAP], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
        # A remote command's own 127 or 124 came from a session that got in (decision D-12).
        ([_rc(127)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
        ([_rc(124)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
        ([TIMED_OUT], RIGHT, ClockRepairResult.NOT_CONNECTED),
        ([NOT_FOUND], RIGHT, ClockRepairResult.NOT_CONNECTED),
        ([NOT_STARTED], RIGHT, ClockRepairResult.NOT_CONNECTED),
        ([NOT_STARTED, _rc(255)], RIGHT, ClockRepairResult.NOT_CONNECTED),
        ([NOT_STARTED, _rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
    ],
)
def test_judge(attempts: list[ClockSetAttempt], verify: ClockReading, expected: ClockRepairResult) -> None:
    assert judge_clock(attempts, verify, tolerance_s=TOLERANCE) is expected


@pytest.mark.parametrize("end", [end for end in RunEnd if end is not RunEnd.EXITED])
def test_only_an_attempt_that_ran_to_its_end_with_status_0_is_ok(end: RunEnd) -> None:
    assert _rc(0).ok
    assert not _rc(0, end=end).ok
    assert not _rc(1).ok


def test_judging_no_attempt_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="without any attempt"):
        judge_clock([], RIGHT, tolerance_s=TOLERANCE)


@pytest.mark.parametrize(
    ("attempts", "expected"),
    [
        ([_rc(255)], ClockRepairResult.NOT_CONNECTED),
        ([_rc(255), TIMED_OUT], ClockRepairResult.NOT_CONNECTED),
        ([_rc(1)], ClockRepairResult.NO_TIME),
        ([_rc(255), _rc(1)], ClockRepairResult.NO_TIME),
        ([NOT_STARTABLE], ClockRepairResult.NOT_CONNECTED),
        ([NOT_FOUND], ClockRepairResult.NOT_CONNECTED),
        ([NOT_STARTABLE, _rc(255)], ClockRepairResult.NOT_CONNECTED),
        ([NOT_STARTABLE, _rc(1)], ClockRepairResult.NO_TIME),
        ([OVER_CAP], ClockRepairResult.NO_TIME),
        # A remote command's own 127 or 124 came from a session that got in (decision D-12).
        ([_rc(127)], ClockRepairResult.NO_TIME),
        ([_rc(124)], ClockRepairResult.NO_TIME),
        ([TIMED_OUT], ClockRepairResult.NOT_CONNECTED),
        ([NOT_STARTED], ClockRepairResult.NOT_CONNECTED),
    ],
)
def test_a_budget_stop_is_not_connected_unless_ntpd_ran(
    attempts: list[ClockSetAttempt], expected: ClockRepairResult
) -> None:
    assert judge_budget_stop(attempts) is expected


def test_a_budget_stop_before_any_attempt_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="without any attempt"):
        judge_budget_stop([])


def test_a_no_time_record_keeps_its_window() -> None:
    assert _reason(_plan(record=_record(ClockRepairResult.NO_TIME, at=NOW))) is RefusalReason.IN_WINDOW


def test_interrupt_stale_keeps_the_window() -> None:
    stuck = _record(ClockRepairResult.IN_PROGRESS, at=NOW - 5)
    done = _record(ClockRepairResult.HELD, at=NOW - 9)
    original = {"a": stuck, "b": done}
    result = interrupt_stale(original)
    assert result["a"].result is ClockRepairResult.INTERRUPTED
    assert result["a"].at == stuck.at
    assert result["b"] is done
    assert original["a"] is stuck
    # The interrupted record still holds its window.
    assert _reason(_plan(record=result["a"])) is RefusalReason.IN_WINDOW


# --- a not-connected repeat is reported at most once per window (owner 2026-10-21, O1) ---------------

NC = ClockRepairResult.NOT_CONNECTED


def _reported_nc(*, at: int, last: int | None) -> ClockRepairRecord:
    return replace(_record(NC, at=at, reported=True), not_connected_reported_at=last)


def test_a_first_not_connected_attempt_is_reported_and_starts_its_quiet_period() -> None:
    record = quiet_repeat(_record(NC, at=NOW), prior=None, window_s=WINDOW)
    assert (record.reported, record.not_connected_reported_at) == (False, NOW)


@pytest.mark.parametrize(("later_s", "quiet"), [(1, True), (WINDOW - 1, True), (WINDOW, False)])
def test_a_not_connected_repeat_inside_the_window_of_the_last_report_is_only_logged(later_s: int, quiet: bool) -> None:
    # The last report went out for the attempt at NOW; a quiet repeat in between keeps that time.
    prior = _reported_nc(at=NOW + later_s - 600, last=NOW)
    record = quiet_repeat(_record(NC, at=NOW + later_s), prior=prior, window_s=WINDOW)
    assert record.reported is quiet
    assert record.not_connected_reported_at == (NOW if quiet else NOW + later_s)
    # A quiet repeat is never owed, so the next pass tries again (it starts no window either); a
    # reported one waits for its report, as every owed report does.
    planned = _plan(record=replace(record, at=NOW))
    assert isinstance(planned, ClockPlan) if quiet else _reason(planned) is RefusalReason.REPORT_OWED


OTHER = [result for result in ClockRepairResult if result is not NC]


@pytest.mark.parametrize("result", OTHER, ids=[result.value for result in OTHER])
def test_any_other_result_is_reported_at_once_and_ends_the_quiet_period(result: ClockRepairResult) -> None:
    prior = _reported_nc(at=NOW - 600, last=NOW - 600)
    record = quiet_repeat(_record(result, at=NOW), prior=prior, window_s=WINDOW)
    assert (record.reported, record.not_connected_reported_at) == (False, None)


@pytest.mark.parametrize("result", OTHER, ids=[result.value for result in OTHER])
def test_a_not_connected_attempt_after_any_other_result_is_reported_at_once(result: ClockRepairResult) -> None:
    # Even a record of another result that carries a time (a state written by hand) ends the row.
    prior = replace(_record(result, at=NOW - 600, reported=True), not_connected_reported_at=NOW - 600)
    record = quiet_repeat(_record(NC, at=NOW), prior=prior, window_s=WINDOW)
    assert (record.reported, record.not_connected_reported_at) == (False, NOW)


# --- only a clock reset, and a record's age as it reads --------------------------------------------


def test_a_finding_of_another_kind_is_never_planned_as_a_clock_repair() -> None:
    # The policy's kinds are the whole repair's: one switched on for the account repair must not
    # make a clock repair of its finding.
    other = Finding(FindingKind.ACCOUNT_SHORT, FINDING.subject, "Speaker 1", "d")
    policy = replace(POLICY, kinds=frozenset({FindingKind.CLOCK_RESET, FindingKind.ACCOUNT_SHORT}))
    assert _reason(_plan(policy=policy, finding=other)) is RefusalReason.KIND_NOT_ENABLED


def test_a_record_dated_after_now_holds_the_speaker_and_says_so_without_a_negative_age() -> None:
    refusal = _plan(record=_record(ClockRepairResult.HELD, at=NOW + 90, reported=True))
    assert _reason(refusal) is RefusalReason.IN_WINDOW
    assert isinstance(refusal, Refusal)
    assert refusal.detail == "the last attempt is dated 90 s after this host's time (its clock was ahead or is behind)"


def test_a_record_dated_now_is_zero_seconds_ago() -> None:
    refusal = _plan(record=_record(ClockRepairResult.HELD, at=NOW, reported=True))
    assert isinstance(refusal, Refusal)
    assert refusal.detail == "the last attempt was 0 s ago"


def _ahead(result: ClockRepairResult, *, by: int = 90) -> ClockRepairRecord:
    last = NOW + by if result is NC else None
    return replace(_record(result, at=NOW + by, reported=True), not_connected_reported_at=last)


def _noted(record: ClockRepairRecord, *, now: int) -> ClockRepairRecord:
    return ahead_times_noted({GONE: record}, now=now, window_s=WINDOW)[GONE]


@pytest.mark.parametrize("result", list(ClockRepairResult), ids=[result.value for result in ClockRepairResult])
def test_a_record_dated_after_now_keeps_its_times_and_counts_from_the_first_pass_that_saw_it(
    result: ClockRepairResult,
) -> None:
    ahead = _ahead(result)
    first = _noted(ahead, now=NOW)
    assert first == replace(ahead, ahead=AheadNote(since=NOW, seen_at=NOW))
    assert _noted(first, now=NOW + 60).ahead == AheadNote(NOW, NOW + 60), "a later pass does not start it again"
    assert _noted(first, now=NOW - 60).ahead == AheadNote(NOW - 60, NOW - 60), "never later than the clock itself"


@pytest.mark.parametrize(
    ("note", "now", "after"),
    [
        # The record's own time is NOW + 90.
        pytest.param(AheadNote(NOW, NOW + 60), NOW + 90, AheadNote(NOW + 30, NOW + 90), id="walked there"),
        pytest.param(AheadNote(NOW - 900, NOW - 860), NOW + 140, AheadNote(NOW + 90, NOW + 140), id="was behind"),
        pytest.param(AheadNote(NOW + 30, NOW + 90), NOW + 150, AheadNote(NOW + 30, NOW + 90), id="settled"),
        pytest.param(
            AheadNote(NOW, NOW + 60), NOW + 90 + WINDOW - 1, AheadNote(NOW + 90, NOW + 89 + WINDOW), id="last"
        ),
        pytest.param(AheadNote(NOW, NOW + 60), NOW + 90 + WINDOW, None, id="over"),
    ],
)
def test_the_note_when_the_clock_has_reached_the_record_s_own_time(
    note: AheadNote, now: int, after: AheadNote | None
) -> None:
    assert _noted(replace(_ahead(ClockRepairResult.HELD), ahead=note), now=now).ahead == after


def test_a_record_dated_now_or_earlier_is_left_as_it_is() -> None:
    records = {
        GONE: _reported_nc(at=NOW, last=NOW - 5),
        FINDING.subject: _record(ClockRepairResult.HELD, at=NOW),
        # Never reported: there is no time it could keep the next report back from.
        "F0F0000000FE": _reported_nc(at=NOW + 90, last=None),
    }
    assert ahead_times_noted(records, now=NOW, window_s=WINDOW) == records


@pytest.mark.parametrize("result", [NC, ClockRepairResult.HELD], ids=["report", "window"])
@pytest.mark.parametrize(("later_s", "held"), [(0, True), (WINDOW - 1, True), (WINDOW, False)])
def test_a_departed_speaker_s_record_dated_ahead_is_kept_a_window_from_when_it_was_seen(
    result: ClockRepairResult, later_s: int, *, held: bool
) -> None:
    records = {GONE: replace(_ahead(result, by=10 * WINDOW), ahead=AheadNote(NOW, NOW))}
    kept = kept_records(records, known=frozenset(), now=NOW + later_s, window_s=WINDOW)
    assert (GONE in kept) is held


def test_a_record_s_own_time_counts_from_the_moment_it_is_reached_during_a_pass() -> None:
    # Noted a whole window ago by a clock that ran behind, which was put right after this pass noted it.
    record = replace(_ahead(ClockRepairResult.HELD), ahead=AheadNote(NOW - WINDOW, NOW - WINDOW))
    assert isinstance(_plan(record=record), ClockPlan)
    assert _reason(_plan(record=replace(record, at=NOW))) is RefusalReason.IN_WINDOW


# --- which records the state keeps -----------------------------------------------------------------

GONE = "F0F0000000FF"


@pytest.mark.parametrize(
    ("record", "kept"),
    [
        # Reported and its window over: nothing needs it once its speaker is gone.
        (_record(ClockRepairResult.HELD, at=NOW - WINDOW, reported=True), False),
        # A not-connected record starts no window, but it carries when the last such attempt was
        # reported: needed until window_s after that, however recent the record's own attempt is.
        (_reported_nc(at=NOW - WINDOW + 1, last=NOW - WINDOW + 1), True),
        (_reported_nc(at=NOW - WINDOW, last=NOW - WINDOW), False),
        (_reported_nc(at=NOW - WINDOW - 1, last=NOW - WINDOW - 1), False),
        (_reported_nc(at=NOW, last=NOW - WINDOW + 1), True),
        (_reported_nc(at=NOW, last=NOW - WINDOW), False),
        # One saved without that time: the next attempt is reported whether it is kept or not.
        (_reported_nc(at=NOW, last=None), False),
        # Another result ended the row, so a time it still carries keeps nothing.
        (
            replace(_record(ClockRepairResult.HELD, at=NOW - WINDOW, reported=True), not_connected_reported_at=NOW),
            False,
        ),
        # Its report is still owed: kept until a notifier took it.
        (_record(ClockRepairResult.HELD, at=NOW - 2 * WINDOW), True),
        # A step may still be running it.
        (_record(ClockRepairResult.IN_PROGRESS, at=NOW - 2 * WINDOW), True),
        # Its window is still open, one second before its end.
        (_record(ClockRepairResult.HELD, at=NOW - WINDOW + 1, reported=True), True),
    ],
)
def test_a_departed_speaker_s_record_goes_once_nothing_needs_it(record: ClockRepairRecord, kept: bool) -> None:
    records = {GONE: record}
    assert (GONE in kept_records(records, known=frozenset(), now=NOW, window_s=WINDOW)) is kept


def test_a_known_speaker_keeps_its_record_whatever_it_holds() -> None:
    # Its not-connected row needs the last report's time, whatever the record's age.
    old = _record(ClockRepairResult.NOT_CONNECTED, at=NOW - 10 * WINDOW, reported=True)
    records = {FINDING.subject: old, GONE: old}
    assert kept_records(records, known=frozenset({FINDING.subject}), now=NOW, window_s=WINDOW) == {FINDING.subject: old}
