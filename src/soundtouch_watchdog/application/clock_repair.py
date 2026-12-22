"""The clock repair step of a watched pass: set each reset speaker's clock over ssh, verify it, record it.

The step runs inside :func:`~.watch_pass.run_pass`, under the state lock, after the site read and
before the pass judges what it read. It takes every ``clock-reset`` finding of the pass's
preliminary classification in subject order and, for each speaker:

1. plans the repair (:func:`~..domain.clock_repair.plan_clock_repair`: switched on, the kind on,
   outside the speaker's window, and no report of its last attempt still owed);
2. checks the step's budget still covers one clock read, then re-reads the clock and checks the
   re-read still calls for it (:func:`~..domain.clock_repair.precondition`). Every refusal of
   these two steps is logged, apart from those that only say the repair is switched off;
3. on a dry run, records ``dry-run`` and sets nothing (its window starts too);
4. on a live run, checks the step's budget still covers finding the sources (the gateway lookup),
   one call and the verify read. Whenever a check before a speaker's first call fails, the speaker
   gets no record at all, the step logs one warning and stops, so it and the speakers after it are
   planned again on the next pass. It then finds the sources; a setter that names none leaves the
   speaker with no record and a warning, and the step goes on. Otherwise it saves an
   ``in-progress`` record BEFORE the first ssh call, so a kill mid-way leaves a record the next
   pass turns into ``interrupted``;
5. tries the setter's sources in order, the first that succeeds winning, and checks before each
   further try that the budget still covers one more call and the verify read; once it does not,
   the step stops after recording the speaker as the domain judges the stop
   (:func:`~..domain.clock_repair.judge_budget_stop`): ``not-connected`` when ssh never got in,
   retried on the next pass, else ``no-time``, whose window starts because ntpd ran;
6. verifies with a fresh read and judges the result (:func:`~..domain.clock_repair.judge_clock`);
7. records the result, not yet reported, and logs one structured line. A ``not-connected``
   attempt inside the window of the last one reported for the speaker is only logged
   (:func:`~..domain.clock_repair.quiet_repeat`): it is retried on the next pass all the same.

A record's detail names every source tried with its exit status, first of all, so that every one
of them survives in the report's ``Tried:`` field (:data:`~..domain.digest.FIELD_LIMIT`
characters): up to 11 sources with names of up to 15 characters (an IPv4 address), a budget
note included, and more generally whenever the lead and those entries alone fit the field.
Beyond that the field is clipped at its end, so the last entries are lost from the report (never
from the log line). What the sources said shares what is left, each keeping its end; attempts in
a row that said the same thing show it once (a changed host key shows as a brief
``ssh host key changed`` while there is room). The fix the setter names for it (the sentence with
the ``ssh-keygen -R`` command) is not part of the detail: the record keeps the first one in its
own ``fix``, and the report shows it on a ``Fix:`` line of its own, bounded only by that line's
own field, so it is whole however many sources were tried, however they failed and after a budget
stop. The log line keeps the detail unbounded, and the fix.

Several speakers may be repaired in one pass: a power cut resets them all at once, and each write
touches one speaker only. The budget bounds the step: it is wall time from the step's start, and
each read, lookup and call is started only while what is left covers it at its own bound, so the
step ends inside its budget as long as each ends inside its own bound. The per-speaker window is
the brake. A live run needs a :class:`~.ports.ClockSetter`; a pass given none (the read-only
commands never give one) plans only dry runs, never a live one, and never writes ahead.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from ..domain.clock_repair import (
    ClockReading,
    ClockRepairRecord,
    ClockRepairResult,
    judge_budget_stop,
    judge_clock,
    plan_clock_repair,
    precondition,
    quiet_repeat,
)
from ..domain.digest import FIELD_LIMIT
from ..domain.repair_types import Refusal, RefusalReason
from .repair_budget import RepairBudget

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from ..domain.clock_repair import ClockPlan, ClockRepairPolicy, ClockSetAttempt
    from ..domain.findings import Finding
    from ..domain.readings import DeviceRef, SiteReading, SpeakerReading
    from .ports import Clock, ClockSetter, SpeakerReader

__all__ = ["ClockRepairPorts", "ClockRepairRun", "ClockRepaired", "StoppedBefore", "repair_clocks"]

logger = logging.getLogger(__name__)

_SEPARATOR = "; "
_SAID = ": "
#: The shortest cut of what a source said that is still shown: "..." and a few characters.
_SHORTEST_CUT = 8
#: Refusals that say only that the owner switched the clock repair off: never logged, as every
#: pass would repeat them for every reset clock.
_SWITCHED_OFF = frozenset({RefusalReason.DISABLED, RefusalReason.KIND_NOT_ENABLED})


class StoppedBefore(StrEnum):
    """What a speaker's clock repair stopped before, as the ``clock_repair_stopped_before`` log field names it."""

    CLOCK_READ = "a clock read"
    FIRST_CALL = "the gateway lookup, one ssh call and the verify read"
    TIME_SOURCE = "a time source"


@dataclass(frozen=True, slots=True, kw_only=True)
class ClockRepairPorts:
    """What a live clock repair writes through and times itself on.

    Attributes:
        setter: Sets a speaker's clock from a time server.
        monotonic: The clock the repair budget is measured on.
    """

    setter: ClockSetter
    monotonic: Callable[[], float] = field(default=time.monotonic)


@dataclass(frozen=True, slots=True, kw_only=True)
class ClockRepairRun:
    """What one pass's repair step runs on.

    Attributes:
        policy: What the owner switched on.
        budget_s: Seconds of wall time the whole step may take, from its start: every clock read,
            gateway lookup and ssh call, dry runs included.
        read_budget_s: The longest one clock read takes (the speaker budget ``reader`` reads in).
        reader: Re-reads and verifies a speaker's clock.
        clock: The watchdog's wall time, for each record's start.
        ports: The setter and the budget's clock; ``None`` plans only dry runs: a live plan has
            nothing to run through, so it is not planned.
        save: Saves the state with these records; called with the ``in-progress`` record before
            each speaker's first ssh call.
    """

    policy: ClockRepairPolicy
    budget_s: float
    read_budget_s: float
    reader: SpeakerReader
    clock: Clock
    ports: ClockRepairPorts | None
    save: Callable[[Mapping[str, ClockRepairRecord]], None]


@dataclass(frozen=True, slots=True)
class ClockRepaired:
    """What the step left behind.

    Attributes:
        records: Every speaker's last clock repair, by device id, this pass's included.
        held: The verify read of each speaker whose repair held, by device id; the pass judges
            these clocks instead of the ones it read before the repair.
        left_s: Seconds of the step's budget it did not spend; the account repair step gets them.
    """

    records: Mapping[str, ClockRepairRecord]
    held: Mapping[str, ClockReading]
    left_s: float


def repair_clocks(
    candidates: Sequence[Finding],
    *,
    site: SiteReading,
    records: Mapping[str, ClockRepairRecord],
    run: ClockRepairRun,
) -> ClockRepaired:
    """Repair the clock of every speaker in ``candidates`` that may be repaired now.

    Args:
        candidates: The pass's clock-reset findings, in subject order.
        site: What the pass read; each finding's speaker is read again at the address there.
        records: Every speaker's last clock repair, by device id, as loaded.
        run: What the step runs on.

    Returns:
        The records after the step and the verify reads of the repairs that held.
    """
    step = _Step(run, records)
    speakers = {reading.device.device_id: reading for reading in site.speakers}
    for finding in candidates:
        reading = speakers.get(finding.subject)
        if reading is not None and not step.repair(finding, reading):
            break
    return ClockRepaired(records=dict(step.records), held=dict(step.held), left_s=step.left_s())


class _Step:
    """One pass's repair step: the records it keeps and the budget it spends."""

    def __init__(self, run: ClockRepairRun, records: Mapping[str, ClockRepairRecord]) -> None:
        self._run = run
        self.records: dict[str, ClockRepairRecord] = dict(records)
        self.held: dict[str, ClockReading] = {}
        self._budget = RepairBudget.for_ports(run.budget_s, run.ports)

    def left_s(self) -> float:
        """Seconds of the budget not spent yet, never below 0."""
        return max(0.0, self._budget.left())

    def repair(self, finding: Finding, reading: SpeakerReading) -> bool:
        """Repair one speaker if it may be; ``False`` once the budget is spent and the step must stop."""
        device = reading.device
        plan = self._plan(finding, reading)
        if plan is None:
            return True
        # Every read is charged to the budget, a dry run's and a re-read the precondition refuses
        # included, so no number of slow speakers can carry the step past it.
        if not self._budget.covers(self._run.read_budget_s):
            return self._stopped(device, StoppedBefore.CLOCK_READ)
        fresh = self._run.reader.read_clock(device)
        refusal = precondition(plan, fresh, tolerance_s=self._run.policy.tolerance_s)
        if refusal is not None:
            _log_refusal(device, refusal)
            return True
        ports = self._run.ports
        if ports is None or plan.dry_run:
            self._keep(device, self._dry_run(fresh))
            return True
        # Checked before the write-ahead: a speaker the budget cannot carry through its gateway
        # lookup, one call and the verify read gets no record, so no window, and is planned again on
        # the next pass with the speakers after it.
        setter = ports.setter
        if not self._budget.covers(setter.sources_budget_s + setter.call_budget_s + self._run.read_budget_s):
            return self._stopped(device, StoppedBefore.FIRST_CALL)
        return self._live(device, fresh, setter)

    def _stopped(self, device: DeviceRef, needed: StoppedBefore) -> bool:
        # The one sign of a speaker the step never reached: it has no record, so no report.
        logger.warning(
            "clock repair stopped before %s (%s): the repair budget of %g s has too little left for %s; it "
            "and the speakers after it are tried on the next pass",
            device.name,
            device.device_id,
            self._run.budget_s,
            needed.value,
            extra={"clock_repair_device": device.device_id, "clock_repair_stopped_before": needed.value},
        )
        return False

    def _plan(self, finding: Finding, reading: SpeakerReading) -> ClockPlan | None:
        now = self._run.clock.now()
        read_at = now if reading.clock_read_at is None else reading.clock_read_at
        before = ClockReading(epoch=reading.clock_epoch, read_at=read_at)
        record = self.records.get(reading.device.device_id)
        plan = plan_clock_repair(finding, before, record=record, policy=self._run.policy, now=now)
        if isinstance(plan, Refusal):
            if plan.reason not in _SWITCHED_OFF:
                _log_refusal(reading.device, plan)
            return None
        # A live plan without a setter is the read path's: nothing it could run, so nothing is planned.
        return plan if plan.dry_run or self._run.ports is not None else None

    def _dry_run(self, fresh: ClockReading) -> ClockRepairRecord:
        return _record(self._run.clock.now(), ClockRepairResult.DRY_RUN, fresh, told=_WOULD_SET)

    def _live(self, device: DeviceRef, fresh: ClockReading, setter: ClockSetter) -> bool:
        # Found before the write-ahead: a setter with no source sends nothing, so it leaves no
        # record and no window, and the speaker is planned again on the next pass.
        sources = setter.sources()
        if not sources:
            _no_source(device)
            return True
        # Taken before the write-ahead replaces it: whether this attempt is reported depends on it.
        prior = self.records.get(device.device_id)
        at = self._run.clock.now()
        self.records[device.device_id] = _record(at, ClockRepairResult.IN_PROGRESS, fresh, told=_SETTING)
        self._run.save(self.records)
        tried = self._tried(setter, sources, device.ip)
        attempts = tried.attempts
        if not tried.in_time:
            told = _told(f"the repair budget of {self._run.budget_s:g} s ran out", attempts)
            record = _record(at, judge_budget_stop(attempts), fresh, told=told)
            self._keep_live(device, record, prior=prior, said=told.said)
            return False
        verify = self._run.reader.read_clock(device)
        result = judge_clock(attempts, verify, tolerance_s=self._run.policy.tolerance_s)
        if result is ClockRepairResult.HELD:
            self.held[device.device_id] = verify
        source = next((a.source for a in attempts if a.ok), None)
        told = _told("", attempts)
        record = replace(_record(at, result, fresh, told=told), source=source, clock_after=verify.epoch)
        self._keep_live(device, record, prior=prior, said=told.said)
        return True

    def _keep_live(
        self, device: DeviceRef, record: ClockRepairRecord, *, prior: ClockRepairRecord | None, said: str
    ) -> None:
        # Every way out of a live attempt comes here, so no attempt skips the not-connected rule.
        self._keep(device, quiet_repeat(record, prior=prior, window_s=self._run.policy.window_s), said=said)

    def _tried(self, setter: ClockSetter, sources: Sequence[str], ip: str) -> _Tried:
        attempts: list[ClockSetAttempt] = []
        for source in sources:
            # The first try's budget was checked before the write-ahead, so a budget stop always
            # follows at least one attempt and never records a speaker nothing was sent to. Each
            # further try keeps the verify read inside the budget too.
            if attempts and not self._budget.covers(setter.call_budget_s + self._run.read_budget_s):
                return _Tried(tuple(attempts), in_time=False)
            attempt = setter.set_from(ip, source)
            attempts.append(attempt)
            if attempt.ok:
                break
        return _Tried(tuple(attempts), in_time=True)

    def _keep(self, device: DeviceRef, record: ClockRepairRecord, *, said: str | None = None) -> None:
        # ``said`` is the record's detail unbounded: the log line is not one field of a message. A
        # record kept here already reported is a not-connected repeat that is only logged.
        self.records[device.device_id] = record
        logger.info(
            "clock repair of %s (%s): %s%s",
            device.name,
            device.device_id,
            record.result.value,
            _quiet_note(record),
            extra={
                "clock_repair_device": device.device_id,
                "clock_repair_result": record.result.value,
                "clock_repair_source": record.source,
                "clock_repair_before": record.clock_before,
                "clock_repair_after": record.clock_after,
                "clock_repair_detail": record.detail if said is None else said,
                "clock_repair_fix": record.fix,
                "clock_repair_report_owed": not record.reported,
            },
        )


def _record(at: int, result: ClockRepairResult, fresh: ClockReading, *, told: _Told) -> ClockRepairRecord:
    # Before a verify read nothing held and nothing was read after: the verified attempt sets both.
    return ClockRepairRecord(
        at=at,
        result=result,
        clock_before=fresh.epoch,
        source=None,
        clock_after=None,
        detail=told.detail,
        reported=False,
        fix=told.fix,
    )


@dataclass(frozen=True, slots=True)
class _Tried:
    """The sources one live repair tried.

    Attributes:
        attempts: Every try, in order; only the last can have set the clock.
        in_time: Whether the budget covered them; ``False`` when it stopped the step before the
            next source.
    """

    attempts: tuple[ClockSetAttempt, ...]
    in_time: bool


@dataclass(frozen=True, slots=True)
class _Told:
    """What a record and its log line say of an attempt's sources, derived together.

    Attributes:
        detail: Every source with its exit status and what it said, bounded to one report field.
        fix: The first fix an attempt named, ``None`` when none did.
        said: The detail unbounded, for the log line.
    """

    detail: str
    fix: str | None
    said: str

    @classmethod
    def of(cls, detail: str) -> _Told:
        """What a record says before any source was tried."""
        return cls(detail=detail, fix=None, said=detail)


_WOULD_SET = _Told.of("would run ntpd -q -n over ssh")
_SETTING = _Told.of("setting the clock over ssh")


def _told(lead: str, attempts: Sequence[ClockSetAttempt]) -> _Told:
    # The one place a record's detail, its fix and the log line's detail come from, so no way out
    # of an attempt can pair a bounded detail with another attempt list's fix.
    return _Told(detail=_joined(lead, attempts, limit=FIELD_LIMIT), fix=_fix(attempts), said=_joined(lead, attempts))


def _log_refusal(device: DeviceRef, refusal: Refusal) -> None:
    # The one sign of a reset clock the step left alone: a window, an owed report, a re-read.
    logger.info(
        "clock repair refused (%s) for %s (%s): %s",
        refusal.reason.value,
        device.name,
        device.device_id,
        refusal.detail,
        extra={"clock_repair_device": device.device_id, "clock_repair_refused": refusal.reason.value},
    )


def _no_source(device: DeviceRef) -> None:
    logger.warning(
        "clock repair of %s (%s) not tried: the clock setter named no time source; it is planned again on "
        "the next pass",
        device.name,
        device.device_id,
        extra={"clock_repair_device": device.device_id, "clock_repair_stopped_before": StoppedBefore.TIME_SOURCE.value},
    )


def _quiet_note(record: ClockRepairRecord) -> str:
    if not record.reported:
        return ""
    return f"; not reported: the last not-connected report was for the attempt at {record.not_connected_reported_at}"


def _fix(attempts: Sequence[ClockSetAttempt]) -> str | None:
    # The first: a changed host key is the speaker's, so every source that met it names the same fix.
    return next((a.fix for a in attempts if a.fix is not None), None)


def _joined(lead: str, attempts: Sequence[ClockSetAttempt], *, limit: int | None = None) -> str:
    """``lead`` and every attempt, each run of attempts that said the same thing showing it once.

    With ``limit``, every ``<source> rc <n>`` is kept and what the sources said shares the rest;
    the result fits in ``limit`` whenever the lead and those names alone do.
    """
    runs = _runs(attempts)
    heads = [", ".join(f"{a.source} rc {a.returncode}" for a in run) for run in runs]
    said = [run[0].detail for run in runs]
    if limit is not None:
        said = _shared(said, room=limit - len(_composed(lead, heads, [""] * len(heads))))
    return _composed(lead, heads, said)


def _runs(attempts: Sequence[ClockSetAttempt]) -> list[list[ClockSetAttempt]]:
    runs: list[list[ClockSetAttempt]] = []
    for attempt in attempts:
        if runs and runs[-1][0].detail == attempt.detail:
            runs[-1].append(attempt)
        else:
            runs.append([attempt])
    return runs


def _composed(lead: str, heads: Sequence[str], said: Sequence[str]) -> str:
    tried = _SEPARATOR.join(head + (_SAID + text if text else "") for head, text in zip(heads, said, strict=True))
    return _SEPARATOR.join(part for part in (lead, tried) if part)


def _shared(said: Sequence[str], *, room: int) -> list[str]:
    # Shortest first, each taking at most an equal share of what is left, so what a short one does
    # not use goes to the longer ones and the total never exceeds ``room``.
    shown = [""] * len(said)
    order = sorted((index for index, text in enumerate(said) if text), key=lambda index: len(said[index]))
    for taken, index in enumerate(order):
        share = room // (len(order) - taken) - len(_SAID)
        shown[index] = _tail(said[index], share)
        room -= len(_SAID) + len(shown[index]) if shown[index] else 0
    return shown


def _tail(text: str, limit: int) -> str:
    # The end is kept, as the setter keeps it: the last thing ssh or ntpd said is why it failed.
    if len(text) <= limit:
        return text
    return "..." + text[-(limit - 3) :] if limit >= _SHORTEST_CUT else ""
