"""Deciding whether and how to repair a speaker's reset clock over ssh.

Pure: nothing here reads a clock, a speaker or the state. The first faulty reading is repaired
(no streak threshold), once per window, and an attempt whose ssh never got in starts no window:
only an attempt where ssh got in and ntpd ran on some source starts one. A speaker whose last
attempt is still owed its report is not tried again until a notifier took that report: the state
keeps one record per speaker, and a new attempt would replace the report before it was sent. A
speaker ssh keeps failing to reach is retried every pass but reported at most once per window
(:func:`quiet_repeat`): every attempt is logged, every result reported.

The host's clock can be wrong for a while, in either direction, so a record can be dated after the
host's time. It keeps its own times and counts from the first pass that saw them ahead
(:func:`ahead_times_noted`). What no stored wall time can show is a jump forward of a clock that
starts to run ahead, was already behind when the attempt was made, or passed the record's own time
while it was behind: the hold then ends early, by at most the size of the jump.

The adapter that runs ssh and the pass step that records results are elsewhere; this module only
plans, checks the re-read, judges the outcome and says which records the state still needs.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from .findings import FindingKind
from .repair_types import Refusal, RefusalReason
from .shell import SSH_FAILED, RunEnd

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from .findings import Finding

__all__ = [
    "AheadNote",
    "ClockPlan",
    "ClockReading",
    "ClockRepairPolicy",
    "ClockRepairRecord",
    "ClockRepairResult",
    "ClockSetAttempt",
    "ahead_times_noted",
    "clock_candidates",
    "interrupt_stale",
    "judge_budget_stop",
    "judge_clock",
    "kept_records",
    "plan_clock_repair",
    "precondition",
    "quiet_repeat",
    "report_owed",
    "starts_window",
]

#: The ends of a call this host cut short before ssh could have got in, so ntpd never ran on the
#: speaker: out of time, no ssh that could be started, or ssh never started because the call's time
#: went waiting for another speaker's first contact. A call stopped for printing past its cap
#: is not one: only a session that got in prints that much, so it keeps the speaker's window like
#: any other failed ntpd.
_NEVER_GOT_IN = frozenset({RunEnd.TIMED_OUT, RunEnd.NOT_STARTABLE, RunEnd.NOT_FOUND, RunEnd.NOT_STARTED})


class ClockRepairResult(StrEnum):
    """How a clock repair ended, as its record and its message name it."""

    HELD = "held"
    DID_NOT_HOLD = "did-not-hold"
    NOT_VERIFIED = "not-verified"
    NO_SOURCE_ANSWERED = "no-source-answered"
    NOT_CONNECTED = "not-connected"
    IN_PROGRESS = "in-progress"
    INTERRUPTED = "interrupted"
    DRY_RUN = "dry-run"
    NO_TIME = "no-time"


@dataclass(frozen=True, slots=True)
class ClockReading:
    """A speaker's clock and the watchdog's wall time when it was read.

    Attributes:
        epoch: The speaker's clock in epoch seconds, ``None`` when none was read.
        read_at: The watchdog's wall time in epoch seconds when the read finished.
    """

    epoch: int | None
    read_at: int


@dataclass(frozen=True, slots=True)
class ClockSetAttempt:
    """One time source tried over ssh.

    Attributes:
        source: The time server asked.
        returncode: The command's exit status; for an ``end`` other than ``EXITED``, the code
            reported beside that end.
        detail: What it printed, in one line.
        fix: What the owner can run to clear the failure, ``None`` when there is nothing to run;
            kept apart from ``detail`` so a report can show it whole however many sources failed.
        end: How the call ended: ``EXITED`` when ssh ran to its end, whatever its status.
    """

    source: str
    returncode: int
    detail: str
    fix: str | None = None
    end: RunEnd = RunEnd.EXITED

    @property
    def ok(self) -> bool:
        """Did the command run to its end and succeed?"""
        return self.end is RunEnd.EXITED and self.returncode == 0


@dataclass(frozen=True, slots=True)
class AheadNote:
    """That a record's own time lay after this host's clock, and what is known of the time since.

    The two moments are stored together, in every save: a pass that is killed after its first save
    leaves a pair that still belongs together.

    Attributes:
        since: The time the record's hold is counted from.
        seen_at: The time of the last pass that looked while the record's time lay ahead, or of the
            one that saw the clock reach it.
    """

    since: int
    seen_at: int


@dataclass(frozen=True, slots=True)
class ClockRepairRecord:
    """The last clock repair of one speaker, kept in the state.

    Attributes:
        at: Epoch seconds the repair was started.
        result: How it ended.
        clock_before: The speaker's clock before the repair, ``None`` if unread.
        source: The time source that held, ``None`` if none did.
        clock_after: The speaker's clock on the verify read, ``None`` if unread.
        detail: One line of what happened.
        reported: Has an owner been told how it ended, or is there nothing to tell (a
            ``not-connected`` repeat :func:`quiet_repeat` only logs)?
        fix: What the owner can run to clear the failure (the first fix an attempt named),
            ``None`` when no attempt named one.
        not_connected_reported_at: For a ``not-connected`` attempt, the start of the last one in
            the speaker's current row of them whose report went out (this one's own when it is
            reported); ``None`` for every other result.
        ahead: What the passes noted that saw :attr:`holds_from` lie after this host's time;
            ``None`` when none did, or when it no longer matters (:func:`ahead_times_noted`).
    """

    at: int
    result: ClockRepairResult
    clock_before: int | None
    source: str | None
    clock_after: int | None
    detail: str
    reported: bool
    fix: str | None = None
    not_connected_reported_at: int | None = None
    ahead: AheadNote | None = None

    @property
    def holds_from(self) -> int | None:
        """The time this record holds its speaker from, as it was taken.

        The attempt's start for one that started a window, the last report's for a ``not-connected``
        one, which only keeps the next such report back; ``None`` when that has no report to count from.
        """
        return self.not_connected_reported_at if self.result is ClockRepairResult.NOT_CONNECTED else self.at

    @property
    def counts_from(self) -> int | None:
        """The time the hold is counted from: the note's while there is one, else :attr:`holds_from`."""
        return self.holds_from if self.ahead is None else self.ahead.since


@dataclass(frozen=True, slots=True)
class ClockRepairPolicy:
    """What the owner switched on.

    Attributes:
        enabled: The master switch for repair.
        dry_run: Plan and record, but do not set any clock.
        kinds: The finding kinds repair is on for.
        window_s: Seconds after an attempt before the same speaker is tried again.
        tolerance_s: How far from the watchdog's wall time a clock may be and count as right.
    """

    enabled: bool
    dry_run: bool
    kinds: frozenset[FindingKind]
    window_s: int
    tolerance_s: int


@dataclass(frozen=True, slots=True)
class ClockPlan:
    """A clock repair that may go ahead.

    Attributes:
        finding: The clock-reset finding it repairs.
        dry_run: Whether to stop short of setting the clock.
        clock_before: The clock reading the plan was made from.
    """

    finding: Finding
    dry_run: bool
    clock_before: ClockReading


def clock_candidates(findings: Iterable[Finding]) -> list[Finding]:
    """Every clock-reset finding of this pass, ordered by subject.

    The first faulty reading is repaired: no streak threshold applies.

    Args:
        findings: All findings of the pass.

    Returns:
        The clock-reset ones, sorted by subject.
    """
    return sorted((f for f in findings if f.kind is FindingKind.CLOCK_RESET), key=lambda f: f.subject)


def plan_clock_repair(
    finding: Finding,
    reading: ClockReading,
    *,
    record: ClockRepairRecord | None,
    policy: ClockRepairPolicy,
    now: int,
) -> ClockPlan | Refusal:
    """Plan a clock repair, or say why there is none.

    The checks run in order: ``DISABLED``, ``KIND_NOT_ENABLED`` (also for a finding that is no
    clock reset), ``IN_WINDOW``, ``REPORT_OWED``.
    An attempt whose ssh never got in (``not-connected``) starts no window. An attempt whose report
    is still owed (:func:`report_owed`) holds the speaker back until a notifier took the report; it
    is judged last, so ``report-owed`` names a speaker that only the owed report holds back.

    Args:
        finding: The clock-reset finding.
        reading: The clock reading the finding came from.
        record: The speaker's last repair record, ``None`` if it never had one.
        policy: What the owner switched on.
        now: The watchdog's wall time in epoch seconds.

    Returns:
        The plan, or the refusal.
    """
    if not policy.enabled:
        return _refuse(RefusalReason.DISABLED, finding, "repair is switched off")
    # The policy's kinds are the whole repair's: one switched on for another repair is no clock reset.
    if finding.kind is not FindingKind.CLOCK_RESET or finding.kind not in policy.kinds:
        return _refuse(RefusalReason.KIND_NOT_ENABLED, finding, f"{finding.kind.value} is not repaired")
    if record is not None and starts_window(record) and _holds(record, now=now, window_s=policy.window_s):
        return _refuse(RefusalReason.IN_WINDOW, finding, _age(record, now=now))
    if record is not None and report_owed(record):
        return _refuse(RefusalReason.REPORT_OWED, finding, f"the {record.result.value} attempt is not reported yet")
    return ClockPlan(finding=finding, dry_run=policy.dry_run, clock_before=reading)


def precondition(plan: ClockPlan, fresh: ClockReading, *, tolerance_s: int) -> Refusal | None:
    """Check a fresh re-read still calls for the repair.

    Args:
        plan: The plan about to run.
        fresh: The speaker's clock read just before running it.
        tolerance_s: How far from the wall time a clock may be and count as right.

    Returns:
        ``NOT_ANSWERING`` when no epoch was read, ``STATE_MOVED`` when the clock is already right,
        else ``None``.
    """
    if fresh.epoch is None:
        return _refuse(RefusalReason.NOT_ANSWERING, plan.finding, "the re-read returned no clock")
    if _within(fresh, tolerance_s):
        return _refuse(RefusalReason.STATE_MOVED, plan.finding, "the clock is already right")
    return None


def judge_clock(attempts: Sequence[ClockSetAttempt], verify: ClockReading, *, tolerance_s: int) -> ClockRepairResult:
    """Judge how a repair ended from its attempts and the verify read.

    Args:
        attempts: The sources tried, in order; never empty.
        verify: The clock read after the attempts.
        tolerance_s: How far from the wall time a clock may be and count as right.

    Returns:
        ``HELD``, ``DID_NOT_HOLD`` or ``NOT_VERIFIED`` when a source succeeded; otherwise
        ``NOT_CONNECTED`` when ssh never got in on any source, else ``NO_SOURCE_ANSWERED``.

    Raises:
        ValueError: ``attempts`` is empty, which is a broken caller, not an outcome.
    """
    if not attempts:
        msg = "a clock repair judged without any attempt"
        raise ValueError(msg)
    if any(a.ok for a in attempts):
        return _judge_verify(verify, tolerance_s)
    if _never_got_in(attempts):
        return ClockRepairResult.NOT_CONNECTED
    return ClockRepairResult.NO_SOURCE_ANSWERED


def judge_budget_stop(attempts: Sequence[ClockSetAttempt]) -> ClockRepairResult:
    """Judge a repair the budget stopped before every source was tried.

    None of the attempts succeeded (the first success ends the tries). Only an attempt where ssh got
    in and ntpd ran keeps the speaker's window; one where ssh never got in leaves it to the next pass.

    Args:
        attempts: The sources tried before the budget ran out, in order; never empty.

    Returns:
        ``NOT_CONNECTED`` when ssh never got in on any of them, else ``NO_TIME``.

    Raises:
        ValueError: ``attempts`` is empty: a speaker the budget cannot reach gets no record at all.
    """
    if not attempts:
        msg = "a budget stop judged without any attempt"
        raise ValueError(msg)
    return ClockRepairResult.NOT_CONNECTED if _never_got_in(attempts) else ClockRepairResult.NO_TIME


def interrupt_stale(records: Mapping[str, ClockRepairRecord]) -> dict[str, ClockRepairRecord]:
    """Turn every ``in-progress`` record into ``interrupted``, keeping its time (and so its window).

    Args:
        records: The records by device id.

    Returns:
        A new mapping; the input is untouched.
    """
    return {
        key: replace(rec, result=ClockRepairResult.INTERRUPTED) if rec.result is ClockRepairResult.IN_PROGRESS else rec
        for key, rec in records.items()
    }


def ahead_times_noted(
    records: Mapping[str, ClockRepairRecord], *, now: int, window_s: int
) -> dict[str, ClockRepairRecord]:
    """``records``, each with the :class:`AheadNote` that holds at ``now``.

    A record is dated ahead when the host's clock ran ahead and was corrected, or when it is behind
    just now: one reading cannot tell which. So the record keeps its own time, and its hold is counted
    from the first pass that saw that time ahead (a clock that falls back further moves this along).

    When the clock has reached the record's own time, the note moves to ``now`` less the time that had
    passed between its two moments. A clock that was behind and is right again gives the record's own
    time exactly; one that walked there gives the first pass that saw it ahead, later by the gap
    between two passes at most. The note stays, so that the own time starts no second hold, until
    neither time can hold any more.

    Args:
        records: The records by device id, as loaded.
        now: The watchdog's wall time in epoch seconds.
        window_s: Seconds a repair, or a report, holds the speaker.

    Returns:
        A new mapping, which the caller stores: a note taken anew on every pass would never end. The
        input is untouched.
    """
    return {
        device_id: replace(record, ahead=None if _is_over(record, now, window_s) else _ahead_at(record, now))
        for device_id, record in records.items()
    }


def kept_records(
    records: Mapping[str, ClockRepairRecord], *, known: Collection[str], now: int, window_s: int
) -> dict[str, ClockRepairRecord]:
    """The records the state still needs: a known speaker's, and a departed one's until nothing needs it.

    A speaker in ``known`` keeps its record whatever it holds (its ``not-connected`` row reads the
    last report's time). A speaker that is not keeps its record while a report of it is owed or a
    step may still be running it (not yet reported), while the window it started is open, and, for a
    ``not-connected`` one, until ``window_s`` passed since the last one reported (:func:`quiet_repeat`):
    a speaker one pass missed is not reported again early.

    Args:
        records: The records by device id.
        known: Every device id the pass read.
        now: The watchdog's wall time in epoch seconds.
        window_s: Seconds after an attempt before the same speaker is tried again.

    Returns:
        A new mapping without the records nothing needs; the input is untouched.
    """
    return {
        device_id: record
        for device_id, record in records.items()
        if device_id in known or not record.reported or _holds(record, now=now, window_s=window_s)
    }


def starts_window(record: ClockRepairRecord) -> bool:
    """Whether ``record`` starts its speaker's window: every attempt but one where ssh never got in.

    Args:
        record: A speaker's last clock repair.

    Returns:
        ``False`` for ``not-connected`` (retried on the next pass), else ``True``.
    """
    return record.result is not ClockRepairResult.NOT_CONNECTED


def quiet_repeat(record: ClockRepairRecord, *, prior: ClockRepairRecord | None, window_s: int) -> ClockRepairRecord:
    """``record`` as it is to be reported: a ``not-connected`` repeat inside the window is only logged.

    A speaker ssh never reaches is retried every pass, and reporting each attempt would send the
    same report every pass. So a ``not-connected`` attempt that follows another one is reported only
    once ``window_s`` passed since the start of the last one reported in that row; until then it is
    marked reported at once (nothing owed) and keeps that time. Any other result is reported as
    usual and ends the row, so a later ``not-connected`` attempt is reported at once.

    Args:
        record: The attempt just made, not yet reported.
        prior: The speaker's record before this attempt, ``None`` if it had none.
        window_s: The quiet period, the speaker's window.

    Returns:
        A new record; the input is untouched.
    """
    if record.result is not ClockRepairResult.NOT_CONNECTED:
        return replace(record, not_connected_reported_at=None)
    if prior is not None and not starts_window(prior) and _holds(prior, now=record.at, window_s=window_s):
        return replace(
            record,
            reported=True,
            not_connected_reported_at=prior.not_connected_reported_at,
            ahead=prior.ahead,
        )
    return replace(record, not_connected_reported_at=record.at)


def report_owed(record: ClockRepairRecord) -> bool:
    """Whether the owner is still owed a report of ``record``: not yet reported and no longer running.

    An ``in-progress`` record is never owed: its step may still be running, and the next pass turns
    one a killed step left into ``interrupted``, which is owed.

    Args:
        record: A speaker's last clock repair.

    Returns:
        ``True`` while a report of it has still to be taken by a notifier that carries it.
    """
    return not record.reported and record.result is not ClockRepairResult.IN_PROGRESS


def _is_over(record: ClockRepairRecord, now: int, window_s: int) -> bool:
    return record.holds_from is None or record.holds_from + window_s <= now


def _ahead_at(record: ClockRepairRecord, now: int) -> AheadNote | None:
    own, note = record.holds_from, record.ahead
    if own is None:
        return None
    if own > now:
        return AheadNote(since=now if note is None else min(note.since, now), seen_at=now)
    if note is None or note.seen_at >= own:
        return note
    # Reached since the last look: at least the time between the note's two moments has passed.
    return AheadNote(since=min(own, now - (note.seen_at - note.since)), seen_at=now)


def _holds(record: ClockRepairRecord, *, now: int, window_s: int) -> bool:
    # The one test of the window, of the report rule and of how long a departed speaker's record is
    # kept for either. The note is brought up to ``now``: the clock may have been set during the pass.
    start = replace(record, ahead=_ahead_at(record, now)).counts_from
    return start is not None and start + window_s > now


def _never_got_in(attempts: Sequence[ClockSetAttempt]) -> bool:
    return all(_attempt_never_got_in(a) for a in attempts)


def _attempt_never_got_in(attempt: ClockSetAttempt) -> bool:
    if attempt.end is not RunEnd.EXITED:
        return attempt.end in _NEVER_GOT_IN
    # ssh ran to its end: only its own 255 says it never got in. A remote command's 124 or 127
    # came from a session that got in. A remote 255 reads the same as ssh's own, a rare case
    # counted as never got in.
    return attempt.returncode == SSH_FAILED


def _judge_verify(verify: ClockReading, tolerance_s: int) -> ClockRepairResult:
    if verify.epoch is None:
        return ClockRepairResult.NOT_VERIFIED
    return ClockRepairResult.HELD if _within(verify, tolerance_s) else ClockRepairResult.DID_NOT_HOLD


def _within(reading: ClockReading, tolerance_s: int) -> bool:
    return reading.epoch is not None and abs(reading.epoch - reading.read_at) <= tolerance_s


def _age(record: ClockRepairRecord, *, now: int) -> str:
    # Said as what it is, never as a negative age.
    if record.at > now:
        ahead = record.at - now
        return f"the last attempt is dated {ahead} s after this host's time (its clock was ahead or is behind)"
    return f"the last attempt was {now - record.at} s ago"


def _refuse(reason: RefusalReason, finding: Finding, detail: str) -> Refusal:
    return Refusal(reason=reason, subject=finding.subject, detail=detail)
