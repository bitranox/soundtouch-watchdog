"""How ``install-service`` judges what ``self-check`` and systemd said, before the start and after it.

``self-check`` is judged by its JSON, never its text. Two outcomes say "not run yet", because the
state file is created by ``serve`` and filled by its first pass: exit 78 whose only problem is
``state-missing``, and exit 1 whose only problem is ``no-pass-yet``. A state file anywhere but in
the unit's state directory fails with 78; a run that printed no report (the runner failed, timed
out, or ``self-check`` crashed) could not tell: 2, naming the runner's code. So could a run whose
only problem is a name lookup its resolver could not answer now (:data:`~.self_check.LOOKUP_UNANSWERED`),
alone (exit 75) or beside the ``state-missing`` of an install not run yet (exit 78): the missing
file is the not-yet-run rule's, and the lookup says nothing about the install. Every other problem
fails with ``self-check``'s exit code (2 when that is no code ``self-check`` gives).

Problems that only describe what earlier passes did or left (:data:`HISTORY_KINDS`) are judged by
when they were left:

* Before the start they are reported (:attr:`Judged.noted`) and do not block, since starting
  ``serve`` is what clears them; beside a blocking problem they are still reported apart from it.
* After the start they count only once serve has run a pass since the start: until then they
  are pending, like "no pass yet", and ``--wait`` keeps waiting for that pass.
* After a pass since the start, a problem of :data:`STANDING_KINDS` that the check before the
  start already noted, about the same thing, stood before the install: it is reported apart
  (:attr:`Judged.noted`) and does not fail the install. That is a notifier that keeps failing
  (the same notifier, named by the problem's ``notifier``), and a corrupt state file no message
  has reported yet (the same file moved aside). Where a failing notifier carries the start
  message (its ``start`` switch, on by default) and no notifier delivers, this is never reached:
  serve refuses to run when its start message reaches no notifier, so systemd restarts it and the
  install fails, on every release. Where every notifier has ``start`` off, serve sends no start
  message and runs, so a lone notifier, or every notifier, failing before and after stands too
  and the install is verified though no notifier delivers. A release that breaks a notifier
  already failing before the install is verified too: the failure looks the same before and
  after. A notifier failing since the start, another corrupt file, a problem without what names
  it (a ``self-check`` too old to name the notifier), anything on a first install, and every
  other kind fails as every problem does. A failing streak seen after a pass since the start is
  never the one seen before it: a completed pass ends it, and a streak that sets the pass since
  the start began since the start. A stale last pass reaches a pass since the start only through
  such a new streak (a completed pass freshens it), and that streak fails the install on its own.

Problems of :data:`NEVER_BLOCKING_KINDS` are reported and never fail an install, before the start
or after it: a damaged Wi-Fi sample database that ``serve``'s start moved aside, whose notice no
message has delivered yet. The sites' updater rolls a release back when its install fails, and a
rollback cannot repair a database. Each verdict is judged as if the check had not reported them
(a run whose only problems they are reads as one with nothing to say, exit 0), and their lines
are kept apart in :attr:`Judged.never_blocking`, beside a blocking problem too: they are neither
what earlier passes left nor what stood before the install (the database may have been found at
this very start).

After the start nothing is verified before a pass has run since it either: a report with nothing to
say about a state whose last pass is an earlier process's says nothing about what was just
installed (a notifier ``self-check`` cannot test), so it is "not yet run" with
:data:`PENDING_AFTER_AN_EARLIER_SERVE` pending. A pass ran "since the start" when
``data.state.last_pass_at`` (when the last completed pass started, epoch seconds) or
``data.state.failing_passes.since`` (when the current streak of failing passes began) lies between
the start and now on the same wall clock (:func:`since_the_start`), so a missing one, one from
before the start, and one from a clock that ran ahead all count as no pass since the start. A
streak that began after the start is this serve's own passes failing.

systemd's word on the unit is folded in by :func:`with_unit_status`: a unit that is not running,
or restarted since the install started it, fails with 1 (``self-check``'s own failing code kept);
a ``systemctl show`` that failed or said too little could not tell (2), unless ``self-check``
already failed, whose finding then stands with the systemctl lines added.

A verdict's exit code is always one of :data:`EXIT_CODES`. (The command can also stop before
any verdict, with ``75``, when its own settings load meets a name lookup the resolver could not
answer now.)
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .install_ports import NO_ENVELOPE
from .self_check import LOOKUP_UNANSWERED, ProblemKind
from .unit_status import SHOWN, UnitStatus, parse_unit_status, unit_failure

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .install_ports import CheckedProblem, CommandResult, InstallPlan, SelfCheckRun

__all__ = [
    "EXIT_CODES",
    "HISTORY_KINDS",
    "NEVER_BLOCKING_KINDS",
    "NOT_YET_RUN_SUMMARY",
    "PENDING_AFTER_AN_EARLIER_SERVE",
    "PENDING_SINCE_START",
    "STANDING_KINDS",
    "VERIFIED_SUMMARY",
    "Judged",
    "Verification",
    "judge_after_start",
    "judge_before_start",
    "not_started",
    "read_unit_status",
    "show_arguments",
    "since_the_start",
    "systemctl_failure",
    "wait_ran_out",
    "with_unit_status",
]

VERIFIED_SUMMARY = "verified"
NOT_YET_RUN_SUMMARY = "installed, not yet run (first pass pending)"
#: The pending line ahead of what earlier passes left, while no pass has completed since the start.
PENDING_SINCE_START = "no pass has completed since the start yet; what earlier passes left is judged once one has"
#: The pending line of a report with nothing to say whose last pass is from before the start.
PENDING_AFTER_AN_EARLIER_SERVE = "no pass has completed since the start yet; the last one was an earlier serve's"
#: Problems that only describe what earlier passes did or left: before the start they are reported,
#: not blocking, since starting ``serve`` is what clears them (a re-install after fixing a broken
#: notifier, or after the service stood still long enough to go stale); after it they count from
#: the first pass since the start, unless one of :data:`STANDING_KINDS` stood before the install.
#: A corrupt state file (``state-corrupt``) is not among them: it is the file as it is now,
#: not a pass's record.
HISTORY_KINDS = frozenset(
    kind.value
    for kind in (
        ProblemKind.LAST_COMPLETED_STALE,
        ProblemKind.PASSES_FAILING,
        ProblemKind.NOTIFIER_FAILING,
        ProblemKind.CORRUPT_NOT_REPORTED,
    )
)


#: Problems reported and never failing an install, before or after the start. A damaged Wi-Fi
#: sample database moved aside (``db-corrupt-not-reported``) is one: the updater rolls a release
#: back when its install fails, and a rollback cannot repair the database (backlog [56]'s class).
NEVER_BLOCKING_KINDS = frozenset({ProblemKind.DB_CORRUPT_NOT_REPORTED.value})


def _notifier_named(problem: CheckedProblem, _run: SelfCheckRun) -> str | None:
    return problem.notifier


def _file_moved_to(_problem: CheckedProblem, run: SelfCheckRun) -> str | None:
    return run.corrupt_moved_to


#: What a problem that can stand before the install is about, by its kind: the notifier it names,
#: or the corrupt file moved aside.
_ABOUT: Final[Mapping[str, Callable[[CheckedProblem, SelfCheckRun], str | None]]] = MappingProxyType(
    {
        ProblemKind.NOTIFIER_FAILING.value: _notifier_named,
        ProblemKind.CORRUPT_NOT_REPORTED.value: _file_moved_to,
    }
)
#: The history problems that can stand before the install after a pass since the start.
#: passes-failing and last-pass-stale never can: a pass since the start is either a completed pass,
#: which ends the streak and freshens the last pass, or the first of a streak that began since the
#: start, a new streak that fails the install on its own beside any stale last pass.
STANDING_KINDS = frozenset(_ABOUT)
#: Every exit code a verdict carries: verified or not yet run, problems, could not tell, configuration.
EXIT_CODES = (0, 1, 2, 78)

_NOT_YET_RUN = (
    (78, frozenset({ProblemKind.STATE_MISSING.value})),
    (1, frozenset({ProblemKind.NONE_COMPLETED.value})),
)
#: What may stand beside an unanswered lookup for the run to be "could not tell": the missing state
#: file of an install not run yet, which is no problem of the install's (the not-yet-run rule).
_BESIDE_AN_UNANSWERED_LOOKUP = frozenset({LOOKUP_UNANSWERED, ProblemKind.STATE_MISSING.value})
_VERIFIED = 0
_PROBLEMS = 1
# The exit code of a failure that is not self-check's verdict: systemctl failed, or self-check said nothing.
_COULD_NOT_TELL = 2
_CONFIG = 78
# The codes self-check reports findings with: problems, an unreadable state, configuration.
_FINDINGS = frozenset({_PROBLEMS, _COULD_NOT_TELL, _CONFIG})


class Verification(StrEnum):
    """What ``self-check`` as the run user said about the install."""

    VERIFIED = "verified"
    NOT_YET_RUN = "not-yet-run"
    FAILED = "failed"
    #: ``--print``: nothing was written, so nothing was checked.
    NOT_CHECKED = "not-checked"


@dataclass(frozen=True, slots=True, kw_only=True)
class Judged:
    """One verdict on the install.

    Attributes:
        verification: Verified, not yet run, or failed.
        exit_code: The verdict's exit code: one of :data:`EXIT_CODES`.
        problems: The failure's lines, or what is still pending.
        summary: The outcome's last line.
        noted: What was reported about earlier passes and did not block: before the start, what
            the check reported about earlier passes; after a pass since the start, the history
            problems that stood before the install (the check before the start reported the same
            ones).
        never_blocking: The lines of every problem of :data:`NEVER_BLOCKING_KINDS` the check
            reported, before or after the start, whatever else it found.
    """

    verification: Verification
    exit_code: int
    problems: tuple[str, ...]
    summary: str
    noted: tuple[str, ...] = ()
    never_blocking: tuple[str, ...] = ()


def judge_before_start(run: SelfCheckRun, *, plan: InstallPlan) -> Judged:
    """The check before the start: what earlier passes left is noted, never blocking.

    Args:
        run: What ``self-check`` said.
        plan: The install it checked.

    Returns:
        The verdict; :attr:`Judged.noted` holds the history lines and
        :attr:`Judged.never_blocking` the never-blocking ones, whatever else blocked.
    """
    never, rest = _split_never_blocking(run)
    return _noting(never, _judged_before_start(rest, plan=plan))


def _judged_before_start(run: SelfCheckRun, *, plan: InstallPlan) -> Judged:
    unusable = _unusable(run, plan=plan)
    if unusable is not None:
        return unusable
    if run.exit_code not in _FINDINGS:
        # 0 with problems, or a code that is not a finding (75: self-check's resolver could not
        # answer for repair.speaker_service_url's name now): judged whole (could not tell).
        return _judge(run, plan=plan)
    history, rest = _split_history(run)
    # Only "problems" (1) with nothing left but history is not yet run; 2 and 78 are judged on
    # what remains, the history still reported apart from it.
    judged = _judge(rest, plan=plan, history_left=bool(history) and run.exit_code == _PROBLEMS)
    return dataclasses.replace(judged, noted=_lines(history))


def judge_after_start(
    run: SelfCheckRun, *, before: SelfCheckRun, plan: InstallPlan, started_at: float, now: float
) -> Judged:
    """A check after the start: what earlier passes left is pending until a pass ran since ``started_at``.

    Args:
        run: What ``self-check`` said.
        before: What the check before the start said: a history problem it noted, and this run
            reports again after a pass since the start, stood before the install.
        plan: The install it checked.
        started_at: The wall clock (epoch seconds) just after the unit was (re)started, so a pass
            the OLD process saved while systemd was still stopping it cannot be read as one since
            the start.
        now: The wall clock when ``self-check`` returned.

    Returns:
        The verdict; strict once a pass has completed since the start but for what stood before
        the install (:attr:`Judged.noted`) and what never blocks (:attr:`Judged.never_blocking`),
        and never verified before.
    """
    never, rest = _split_never_blocking(run)
    return _noting(never, _judged_after_start(rest, before=before, plan=plan, started_at=started_at, now=now))


def _judged_after_start(
    run: SelfCheckRun, *, before: SelfCheckRun, plan: InstallPlan, started_at: float, now: float
) -> Judged:
    unusable = _unusable(run, plan=plan)
    if unusable is not None:
        return unusable
    history, rest = _split_history(run)
    ran = any(since_the_start(at, started_at=started_at, now=now) for at in (run.last_pass_at, run.failing_since))
    if ran:
        # A check before the start that blocked never gets here: the install was not started.
        noted = (_subject(problem, run=before) for problem in _split_history(before)[0])
        stood = frozenset(subject for subject in noted if subject is not None)
        return _judge_since_the_start(run, stood=stood, plan=plan)
    if run.exit_code == _VERIFIED and not run.problems:
        return Judged(
            verification=Verification.NOT_YET_RUN,
            exit_code=0,
            problems=(PENDING_AFTER_AN_EARLIER_SERVE,),
            summary=NOT_YET_RUN_SUMMARY,
        )
    if run.exit_code != _PROBLEMS or not history:
        return _judge(run, plan=plan)
    judged = _judge(rest, plan=plan, history_left=True)
    never = ProblemKind.NONE_COMPLETED.value in _kinds(rest.problems)
    lead = () if judged.verification is Verification.FAILED or never else (PENDING_SINCE_START,)
    return dataclasses.replace(judged, problems=(*lead, *judged.problems, *_lines(history)))


def since_the_start(at: int | None, *, started_at: float, now: float) -> bool:
    """Whether a pass that started at ``at`` started since ``started_at``, by a clock that did not run ahead of ``now``.

    ``at`` (a last completed pass, or the first pass of a failing streak) is whole seconds, so the
    start's second counts: a pass that began in the same second as the start is since it.

    Examples:
        >>> since_the_start(1_000, started_at=999.6, now=1_005.0)
        True
        >>> since_the_start(990, started_at=999.6, now=1_005.0), since_the_start(None, started_at=999.6, now=1_005.0)
        (False, False)
        >>> since_the_start(2_000, started_at=999.6, now=1_005.0)
        False
    """
    return at is not None and math.floor(started_at) <= at <= now


def show_arguments(unit_name: str) -> tuple[str, ...]:
    """``systemctl``'s arguments for the unit's status (:data:`~.unit_status.SHOWN`)."""
    return ("show", "-p", SHOWN, unit_name)


def read_unit_status(shown: CommandResult, *, unit_name: str) -> UnitStatus | Judged:
    """The unit's status from a ``systemctl show``, or the could-not-tell verdict when it gave none.

    Args:
        shown: The finished ``systemctl show -p`` :data:`~.unit_status.SHOWN` call.
        unit_name: The unit asked about.

    Returns:
        The status, or a failure with exit 2 naming what systemctl said.
    """
    failed = systemctl_failure(shown, *show_arguments(unit_name))
    if failed is not None:
        return failed
    status = parse_unit_status(shown.stdout)
    if status is not None:
        return status
    said = " | ".join(line for line in shown.stdout.splitlines() if line.strip())
    return Judged(
        verification=Verification.FAILED,
        exit_code=_COULD_NOT_TELL,
        problems=(f"systemctl show {unit_name} did not report {SHOWN}: {said}",),
        summary=f"failed: could not tell whether {unit_name} runs",
    )


def with_unit_status(
    judged: Judged, shown: CommandResult, *, unit_name: str, baseline: UnitStatus | None = None
) -> Judged:
    """``judged``, unless systemd says the unit is not running, restarted since ``baseline``, or cannot say.

    Args:
        judged: What ``self-check`` said.
        shown: The ``systemctl show`` asked after it.
        unit_name: The unit.
        baseline: The status right after the start; ``None`` when that was not read.

    Returns:
        The worse of the two: a failing ``self-check`` keeps its code and lines, with systemd's
        failure (or the systemctl lines that could not tell) added.
    """
    status = read_unit_status(shown, unit_name=unit_name)
    if isinstance(status, Judged):
        if judged.verification is not Verification.FAILED:
            # What stood before the install and what never blocks stay reported beside the could-not-tell.
            return dataclasses.replace(status, noted=judged.noted, never_blocking=judged.never_blocking)
        return dataclasses.replace(judged, problems=(*judged.problems, *status.problems))
    failure = unit_failure(unit_name, status, baseline=baseline)
    if failure is None:
        return judged
    code = judged.exit_code if judged.verification is Verification.FAILED else _PROBLEMS
    return dataclasses.replace(
        judged,
        verification=Verification.FAILED,
        exit_code=code,
        problems=(failure, *judged.problems),
        summary=f"failed: {failure}",
    )


def systemctl_failure(result: CommandResult, *arguments: str) -> Judged | None:
    """The could-not-tell verdict (2) for a ``systemctl`` call that failed, quoting it; ``None`` when it did not."""
    if result.returncode == 0:
        return None
    said = [line for line in (result.stderr + "\n" + result.stdout).splitlines() if line.strip()]
    command = " ".join(("systemctl", *arguments))
    return Judged(
        verification=Verification.FAILED,
        exit_code=_COULD_NOT_TELL,
        problems=(f"{command} exited {result.returncode}", *said),
        summary=f"failed: {command} exited {result.returncode}",
    )


def not_started(before: Judged) -> Judged:
    """The verdict of an install that was not started: a failure says the unit was written but not started."""
    if before.verification is not Verification.FAILED:
        return before
    return dataclasses.replace(before, summary=f"{before.summary}; the unit was written but not started")


def wait_ran_out(judged: Judged, *, wait_s: float) -> Judged:
    """``--wait`` is spent and the install is still pending: a failure (1) naming what is pending.

    What never blocks stays reported: a pending check reports it as any other does.
    """
    return Judged(
        verification=Verification.FAILED,
        exit_code=_PROBLEMS,
        problems=judged.problems,
        summary=f"failed: not verified within --wait {wait_s:g} s; still pending: " + "; ".join(judged.problems),
        never_blocking=judged.never_blocking,
    )


def _unusable(run: SelfCheckRun, *, plan: InstallPlan) -> Judged | None:
    if run.state_file is not None and PurePosixPath(run.state_file).parent != plan.state_directory:
        return _elsewhere(run.state_file, plan=plan)
    if _kinds(run.problems) == frozenset({NO_ENVELOPE}):
        # The runner's own exit code (systemd-run refused, timed out, the executable did not start)
        # is no verdict of self-check's: it stays in the problem line, never becomes the exit code.
        summary = f"failed: self-check as {plan.identity.user} printed no report"
        return _failed(_lines(run.problems), code=_COULD_NOT_TELL, summary=summary)
    return None


def _judge(run: SelfCheckRun, *, plan: InstallPlan, history_left: bool = False) -> Judged:
    kinds = _kinds(run.problems)
    lines = _lines(run.problems)
    if run.exit_code == _VERIFIED and not run.problems:
        return Judged(verification=Verification.VERIFIED, exit_code=0, problems=(), summary=VERIFIED_SUMMARY)
    if (run.exit_code, kinds) in _NOT_YET_RUN or (history_left and not kinds):
        return Judged(verification=Verification.NOT_YET_RUN, exit_code=0, problems=lines, summary=NOT_YET_RUN_SUMMARY)
    if LOOKUP_UNANSWERED in kinds and kinds <= _BESIDE_AN_UNANSWERED_LOOKUP:
        summary = f"failed: self-check as {plan.identity.user} could not tell: a name lookup went unanswered"
        return _failed(lines, code=_COULD_NOT_TELL, summary=summary)
    code = run.exit_code if run.exit_code in EXIT_CODES and run.exit_code != _VERIFIED else _COULD_NOT_TELL
    return _failed(lines, code=code, summary=f"failed: self-check as {plan.identity.user} exited {run.exit_code}")


@dataclass(frozen=True, slots=True)
class _Subject:
    """What one problem of :data:`STANDING_KINDS` is about: its kind and the notifier or file it names."""

    kind: str
    about: str | None


def _subject(problem: CheckedProblem, *, run: SelfCheckRun) -> _Subject | None:
    """The notifier or corrupt file a problem of ``run`` is about; ``None`` when it can never stand.

    A problem of another kind, or one that does not name its notifier or file, is ``None``: it
    fails closed, since nothing tells it from another of its kind.
    """
    named = _ABOUT.get(problem.kind)
    about = None if named is None else named(problem, run)
    return None if about is None else _Subject(kind=problem.kind, about=about)


def _judge_since_the_start(run: SelfCheckRun, *, stood: frozenset[_Subject], plan: InstallPlan) -> Judged:
    """``run`` judged whole, but for the history problems in ``stood``: reported apart, never failing."""
    if run.exit_code not in _FINDINGS:
        return _judge(run, plan=plan)
    carried = tuple(problem for problem in run.problems if _stands(problem, run=run, stood=stood))
    live = tuple(problem for problem in run.problems if not _stands(problem, run=run, stood=stood))
    if run.exit_code == _PROBLEMS and carried and not live:
        summary = f"{VERIFIED_SUMMARY}; {len(carried)} problem(s) that stood before the install still stand"
        return Judged(
            verification=Verification.VERIFIED, exit_code=0, problems=(), summary=summary, noted=_lines(carried)
        )
    judged = _judge(dataclasses.replace(run, problems=live), plan=plan)
    return dataclasses.replace(judged, noted=_lines(carried))


def _stands(problem: CheckedProblem, *, run: SelfCheckRun, stood: frozenset[_Subject]) -> bool:
    subject = _subject(problem, run=run)
    return subject is not None and subject in stood


def _split_never_blocking(run: SelfCheckRun) -> tuple[tuple[CheckedProblem, ...], SelfCheckRun]:
    """The problems of :data:`NEVER_BLOCKING_KINDS`, and ``run`` as it would read without them.

    ``self-check`` exits 1 for any problem, so a run whose only problems they are reads as one
    that found nothing (exit 0); any other exit code stays, its finding being another's.
    """
    never = tuple(problem for problem in run.problems if problem.kind in NEVER_BLOCKING_KINDS)
    if not never:
        return (), run
    rest = tuple(problem for problem in run.problems if problem.kind not in NEVER_BLOCKING_KINDS)
    code = _VERIFIED if run.exit_code == _PROBLEMS and not rest else run.exit_code
    return never, dataclasses.replace(run, problems=rest, exit_code=code)


def _noting(never: tuple[CheckedProblem, ...], judged: Judged) -> Judged:
    """``judged`` with the never-blocking lines in their own field."""
    if not never:
        return judged
    return dataclasses.replace(judged, never_blocking=_lines(never))


def _split_history(run: SelfCheckRun) -> tuple[tuple[CheckedProblem, ...], SelfCheckRun]:
    history = tuple(problem for problem in run.problems if problem.kind in HISTORY_KINDS)
    rest = tuple(problem for problem in run.problems if problem.kind not in HISTORY_KINDS)
    return history, dataclasses.replace(run, problems=rest)


def _kinds(problems: tuple[CheckedProblem, ...]) -> frozenset[str]:
    return frozenset(problem.kind for problem in problems)


def _lines(problems: tuple[CheckedProblem, ...]) -> tuple[str, ...]:
    return tuple(problem.message for problem in problems)


def _failed(lines: tuple[str, ...], *, code: int, summary: str) -> Judged:
    return Judged(verification=Verification.FAILED, exit_code=code, problems=lines, summary=summary)


def _elsewhere(state_file: str, *, plan: InstallPlan) -> Judged:
    user = plan.identity.user
    message = (
        f"self-check as {user} uses the state file {state_file}, not one in the unit's state directory "
        f"{plan.state_directory}. Either a configuration layer above {plan.dropin.path} sets "
        f"watchdog.state.directory (a host file, the app layer's config.toml, or {user}'s own user "
        f"configuration), or the drop-in is not read: {plan.dropin.path.parent} unreadable to {user}, or "
        "LIB_LAYERED_CONFIG_ETC in root's environment having put it where the service does not look"
    )
    return _failed((message,), code=_CONFIG, summary=f"failed: the state file of {user} is not the unit's")
