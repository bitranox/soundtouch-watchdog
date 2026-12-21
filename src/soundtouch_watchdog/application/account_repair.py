"""The account repair step: re-read, write ahead, adopt or store, settle; the next regular pass judges.

One repair per call, for the plan :func:`~..domain.repair_choice.choose_repair` picked: an
``account-short`` plan adopts into the account's copy, a ``short`` plan stores to the target's
own buttons (``STORE_GAP_S`` apart, as the store's own sharing needs). Every step below holds for
both; a write is the adopt or the store its plan names:

1. reserves the plan's own worst case as the live repair runs it, before anything is read or
   recorded: the re-read (one speaker read and one service call per wave of ``max_parallel``
   addresses of the account, a box answering for several speakers read once, as a pass reads it),
   one write call per write, the gaps between stores and the settle. A dry run reserves the same, so it never reports a
   plan the live repair would refuse for want of time. A plan more than the whole repair budget
   is refused ``budget-too-small``, a standing refusal whose alert note says what to raise, since
   no pass carries it; one that only needs more than this pass left after the clock and wedge
   steps is refused ``no-time``, naming the seconds needed and left. Either way nothing is sent and nothing
   is recorded;
2. re-reads every speaker of the account with the service's copy for it, reads the clock once (the
   record's start, from which a later pass measures the repair's age, and the time the
   precondition and any refusal are stamped with), and runs
   :func:`~..domain.account_repair.precondition`; a refusal sends nothing and records nothing.
   Every attempt that re-read hands the re-read back so the caller can take the account's view
   from it, but only when it judges every speaker of the account
   (:func:`~..domain.account_repair.read_whole`);
3. on a dry run (the policy's for the plan's kind, :meth:`~..domain.account_repair.AccountRepairPolicy.dry_for`;
   no :class:`AccountRepairPorts`, which allows dry runs only; or a store plan without a storer)
   records ``dry-run``, naming what the live repair would write and from where, and sends
   nothing;
4. on a live run saves the ``in-progress`` record BEFORE the first adopt, so a kill mid-way
   leaves a record the next pass turns into ``interrupted``; sends the writes one at a time and
   stops at the first that fails (a write is never retried in a pass);
5. when no adopt may have reached the service (each was never sent, refused or unauthorized),
   saves the account's record back as it was before the attempt and ends refused
   ``nothing-written``, naming the failure's class: no window starts, nothing is reported, and
   the next pass may plan the account again. The line is a warning when the service itself said
   no (refused, unauthorized), which repeats every pass until a person acts;
6. otherwise waits ``settle_s`` and records ``not-verified`` with the writes that may have
   reached the service and every speaker of the account pending, each once: nothing verifies
   inside the repair's own pass, and the next REGULAR pass's own readings judge the pending
   speakers (:func:`~..domain.account_repair.judge_repair`).

Every detail names the account by its ending only. :func:`repair_first_account` asks for plans
until one is performed: a plan refused before its write-ahead record does not use up the pass's
one repair, and at most one is performed, one that wrote nothing included; a chooser that offers
an account already refused in this pass ends the step.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import chain
from typing import TYPE_CHECKING

from ..domain.account_repair import precondition, read_whole
from ..domain.baseline import shortened_account
from ..domain.findings import FindingKind
from ..domain.repair import RepairOutcome
from ..domain.repair_types import AdoptFailure, Refusal, RefusalReason, RepairAction, RepairResult
from .repair_budget import RepairBudget
from .site import SERVICE_CALLS_PER_ADDRESS, by_address, read_address, speaker_waves

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from ..domain.account_repair import AccountRepairPolicy, AccountRepairs
    from ..domain.readings import DeviceRef, SpeakerReading
    from ..domain.repair import RepairPlan
    from ..domain.repair_types import AdoptAttempt, RepairWrite
    from .ports import Clock, PresetStorer, RepairWriter
    from .site import SiteAccess

__all__ = [
    "PRESET_BUTTONS",
    "STORE_GAP_S",
    "AccountRepairPorts",
    "AccountRepairResult",
    "AccountRepairRun",
    "RepairWrites",
    "repair_first_account",
    "repair_reserve_s",
    "run_repair",
    "runs_live",
]

logger = logging.getLogger(__name__)

#: The preset buttons of a SoundTouch speaker. A plan adopts at most one write per button, so a
#: repair of all six (a wiped service copy) is the largest one plan writes, and the size the load
#: check holds ``repair.repair_budget_s`` to. A speaker that reported more buttons would make a
#: larger plan; the run-time reserve, which counts the plan's own writes, refuses that one
#: ``budget-too-small`` when the whole budget does not fit it.
PRESET_BUTTONS = 6

#: The failures of an attempt that wrote nothing which the service itself answered: it said no
#: (an endpoint it lacks, a control area that asks for credentials) and will say so again every
#: pass until a person acts, so the refusal is logged as a warning. ``not-sent`` (no connection
#: was made) passes with the service's outage and stays at the level of routine refusals.
_ANSWERED_NO = frozenset({AdoptFailure.REFUSED, AdoptFailure.UNAUTHORIZED})

#: Seconds between two stores of one plan: each store fires an account-wide share, and the home
#: guard that restores presets the same way spaces its stores so. Fixed, not a setting.
STORE_GAP_S = 1.5


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountRepairPorts:
    """What a live account repair writes through, waits on and times itself on.

    Attributes:
        writer: Adopts a speaker's preset into the account's copy; ``None`` holds every adopt plan dry.
        wait: Sleeps the settle and the gaps between stores, in seconds.
        monotonic: The clock the repair budget is measured on.
        storer: Stores a preset to a speaker's own button, for a ``short`` plan; ``None`` holds
            every store plan dry.
    """

    writer: RepairWriter | None = None
    wait: Callable[[float], None] = field(default=time.sleep)
    monotonic: Callable[[], float] = field(default=time.monotonic)
    storer: PresetStorer | None = None

    def call_budget_s(self, action: RepairAction) -> float | None:
        """The longest one write of ``action`` takes: the storer's for a store, the writer's for an adopt.

        Returns:
            The bound, or ``None`` when these ports carry no port for ``action``.
        """
        port = self.writer if action is RepairAction.ADOPT else self.storer
        return None if port is None else port.call_budget_s

    def send(self, write: RepairWrite) -> AdoptAttempt:
        """Send ``write`` through the port its action names.

        Raises:
            ValueError: A write asked of ports without its port.
        """
        if write.action is RepairAction.ADOPT:
            if self.writer is None:
                raise ValueError("these ports carry no writer")
            return self.writer.adopt(write)
        if self.storer is None:
            raise ValueError("these ports carry no storer")
        return self.storer.store(write)


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountRepairRun:
    """What one pass's account repair step runs on.

    Attributes:
        policy: What the owner switched on; its dry run for the plan's kind holds the repair dry.
        ending_width: How many last characters of an account id every detail shows: the pass's
            one width for every account it names.
        budget_s: Seconds of wall time the step may take from its start, every read and call included.
        whole_budget_s: The pass's whole repair budget, before the clock step took its share: a plan
            that needs more is never carried, whatever a pass leaves.
        budget_advice: What a refusal of such a plan says to raise, given the seconds it needs: the
            settings that would carry it.
        read_budget_s: The longest one speaker read takes.
        service_budget_s: The longest one service call takes.
        max_parallel: How many speakers are re-read at once.
        settle_s: Seconds waited after the last write.
        quiet_s: How long the account must have stood unchanged.
        site: Re-reads the speakers and the service's copy; it can write nothing.
        clock: The watchdog's wall time, for the record's start.
        ports: The writer and the budget's clock; ``None`` allows dry runs only.
        save: Saves the state with these repairs; called with the ``in-progress`` record before the
            first adopt.
    """

    policy: AccountRepairPolicy
    ending_width: int
    budget_s: float
    whole_budget_s: float
    budget_advice: Callable[[float], str]
    read_budget_s: float
    service_budget_s: float
    max_parallel: int
    settle_s: int
    quiet_s: int
    site: SiteAccess
    clock: Clock
    ports: AccountRepairPorts | None
    save: Callable[[AccountRepairs], None]


@dataclass(frozen=True, slots=True)
class AccountRepairResult:
    """What one repair attempt left behind.

    Attributes:
        repairs: The account repairs after it: unchanged when it was refused.
        outcome: How it ended; ``before`` holds the re-read of a performed repair, and is empty
            for a refusal.
        reread: The re-read of every speaker of the account, by device id, when every one was
            read well enough to judge (answered as itself, radio source READY, not wedged, copy
            read), refused or not; ``None`` when nothing was re-read or the re-read fails that for
            a speaker, so it never stands for a part of the account or for presets planning
            would not trust.
    """

    repairs: AccountRepairs
    outcome: RepairOutcome
    reread: Mapping[str, SpeakerReading] | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RepairWrites:
    """The writes a repair sends after its re-read, as its reserve counts them.

    Attributes:
        slots: Slots the plan writes.
        call_budget_s: The longest one write takes.
        gap_s: Seconds waited between two writes (``STORE_GAP_S`` for stores, none for adopts).
    """

    slots: int
    call_budget_s: float
    gap_s: float = 0.0


@dataclass(frozen=True, slots=True, kw_only=True)
class _Reread:
    # What the re-read before a repair gave: every reading, the readings the result may hand back
    # (``None`` unless they may stand for the account's view), and the clock read right after it.
    readings: Mapping[str, SpeakerReading]
    whole: Mapping[str, SpeakerReading] | None
    at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class _Unwritten:
    # The last attempt of a repair none of whose writes may have reached the copy, and its failure.
    last: AdoptAttempt
    failure: AdoptFailure


def run_repair(
    plan: RepairPlan, run: AccountRepairRun, repairs: AccountRepairs, *, budget: RepairBudget | None = None
) -> AccountRepairResult:
    """Perform ``plan`` if its account still calls for it and the budget carries it.

    Args:
        plan: The plan to perform.
        run: What the step runs on.
        repairs: The account repairs as the pass holds them.
        budget: The step's budget, shared with earlier attempts; a fresh ``run.budget_s`` when ``None``.

    Returns:
        The repairs after the attempt and how it ended.
    """
    budget = budget if budget is not None else RepairBudget.for_ports(run.budget_s, run.ports)
    live = _live_ports(plan, run)
    # A dry run reserves what the live repair would, so it never reports a plan the live repair
    # would be refused for want of time.
    needed = _needed_s(plan, run)
    if not budget.covers(needed):
        refusal = _short_of_time(plan, run, needed=needed, left=budget.left(), dry=live is None)
        # A budget too short for this plan refuses it every pass it is due: say so where it is seen.
        outcome = _refusal_outcome(plan, refusal, at=run.clock.now())
        return _ended(plan, repairs, outcome, reread=None, level=logging.WARNING)
    fresh = _reread(plan, run)
    # After the re-read: the record's start is what the minimum age before judging and the hour a
    # pending speaker is waited for run from, so it must not lie before the speakers answered.
    # Read once: a refusal is stamped with the time the precondition judged at.
    at = run.clock.now()
    # Handed back, refused or not, only when it may stand for the account's view.
    reread = _Reread(readings=fresh, whole=fresh if read_whole(plan, fresh) else None, at=at)
    refusal = precondition(plan, fresh, now=at, quiet_s=run.quiet_s)
    if refusal is not None:
        return _ended(plan, repairs, _refusal_outcome(plan, refusal, at=at), reread=reread.whole)
    if live is None:
        detail = f"would {_written(plan, run, plan.writes)} (the live repair's {needed:g} s fit the budget)"
        outcome = _outcome(plan, RepairResult.DRY_RUN, sent=(), reread=reread, detail=detail)
        return _ended(plan, repairs, outcome, reread=reread.whole)
    return _live(plan, run, repairs, ports=live, reread=reread)


def runs_live(plan: RepairPlan, run: AccountRepairRun) -> bool:
    """Whether :func:`run_repair` performs ``plan`` live on ``run``, never only dry.

    The decision :func:`run_repair` takes itself: ``run`` has ports, ``plan``'s kind does not run
    dry under the policy, and the ports carry a writer for each action the plan takes.

    Args:
        plan: The plan to perform.
        run: What the step runs on.

    Returns:
        ``True`` when its writes would be sent.
    """
    return _live_ports(plan, run) is not None


def _live_ports(plan: RepairPlan, run: AccountRepairRun) -> AccountRepairPorts | None:
    # The one decision between live and dry: ports to write through, or none. The kind's own dry
    # run decides, and a plan with nothing to write its action through stays dry: each preset
    # writer goes live on its own switch, so serve may carry a storer and no writer, or the reverse.
    ports = run.ports
    if ports is None or run.policy.dry_for(plan.kind):
        return None
    actions = {write.action for write in plan.writes}
    if ports.storer is None and RepairAction.STORE in actions:
        return None
    if ports.writer is None and RepairAction.ADOPT in actions:
        return None
    return ports


def repair_first_account(
    choose: Callable[[Collection[str]], RepairPlan | None], run: AccountRepairRun, repairs: AccountRepairs
) -> tuple[AccountRepairResult, ...]:
    """Ask ``choose`` for a plan, leaving out every account refused so far, until one is performed.

    A plan refused before its write-ahead record (``no-time``, ``not-quiet``, ...) does not use
    up the pass's one repair; at most one repair is performed. All attempts share one budget.

    Args:
        choose: The plan for the accounts not given, or ``None`` when none is due.
        run: What the step runs on.
        repairs: The account repairs as the pass holds them.

    Returns:
        Every attempt in order; only the last can have been performed.
    """
    budget = RepairBudget.for_ports(run.budget_s, run.ports)
    attempts: list[AccountRepairResult] = []
    refused: list[str] = []
    plan = choose(tuple(refused))
    while plan is not None:
        attempt = run_repair(plan, run, repairs, budget=budget)
        attempts.append(attempt)
        if not _refused_before_writing(attempt):
            break
        refused.append(plan.account)
        plan = choose(tuple(refused))
        if plan is not None and plan.account in refused:
            # A chooser that ignores what it is told to leave out would be asked forever.
            logger.error(
                "account repair: account %s was offered again after it was refused; the step ends", _ending(plan, run)
            )
            break
    return tuple(attempts)


def _refused_before_writing(attempt: AccountRepairResult) -> bool:
    # An attempt that sent adopts used up the pass's repair even when none of them wrote.
    refusal = attempt.outcome.refusal
    return refusal is not None and refusal.reason is not RefusalReason.NOTHING_WRITTEN


def repair_reserve_s(
    *, waves: int, read_budget_s: float, service_budget_s: float, writes: RepairWrites, settle_s: float
) -> float:
    """What a live repair reserves before its write-ahead record, at worst; a dry run reserves the same.

    The re-read takes one speaker read and the service calls one address costs
    (``SERVICE_CALLS_PER_ADDRESS``, as a pass reads it) per wave of addresses, then one write call
    per slot, a gap between two writes and the settle. The load check sizes ``repair.repair_budget_s`` by the same sum,
    so the two cannot disagree on what one repair needs.

    Args:
        waves: Waves of addresses the account's speakers are re-read in.
        read_budget_s: The longest one speaker read takes.
        service_budget_s: The longest one service call takes.
        writes: How many writes follow, how long one takes at most, and the gap between two.
        settle_s: Seconds waited after the last write.

    Returns:
        Seconds.

    Examples:
        >>> one = RepairWrites(slots=1, call_budget_s=30)
        >>> repair_reserve_s(waves=1, read_budget_s=30, service_budget_s=30, writes=one, settle_s=5)
        95.0
        >>> six = RepairWrites(slots=6, call_budget_s=30)
        >>> repair_reserve_s(waves=1, read_budget_s=30, service_budget_s=30, writes=six, settle_s=5)
        245.0
        >>> stores = RepairWrites(slots=6, call_budget_s=30, gap_s=1.5)
        >>> repair_reserve_s(waves=1, read_budget_s=30, service_budget_s=30, writes=stores, settle_s=5)
        252.5
    """
    reread = float(waves * (read_budget_s + SERVICE_CALLS_PER_ADDRESS * service_budget_s))
    slots = writes.slots
    return reread + slots * writes.call_budget_s + max(0, slots - 1) * writes.gap_s + settle_s


def _short_of_time(plan: RepairPlan, run: AccountRepairRun, *, needed: float, left: float, dry: bool) -> Refusal:
    # A plan the whole budget cannot carry is refused every pass it is due, whatever the clock and
    # wedge steps leave, until a person raises the budget: a standing refusal, whose alert note says
    # what to raise. One that only ran short of what this pass left clears on a pass whose clock and
    # wedge steps take less.
    reserves = " (what the live repair reserves)" if dry else ""
    if needed > run.whole_budget_s:
        detail = (
            f"needs {needed:g} s{reserves}, more than the whole repair budget ({run.whole_budget_s:g} s): "
            f"repair cannot run on this account; {run.budget_advice(needed)}"
        )
        return Refusal(RefusalReason.BUDGET_TOO_SMALL, plan.target.device_id, detail)
    return Refusal(RefusalReason.NO_TIME, plan.target.device_id, f"needs {needed:g} s{reserves}, {left:g} s left")


def _needed_s(plan: RepairPlan, run: AccountRepairRun) -> float:
    # What the live repair of this plan reserves, dry run or not. The re-read reads each address
    # once, in the waves a pass reads the site in. A run without the port to ask has no bound of
    # its own: an adopt is one service call (the writer is built with that budget), a store one
    # speaker call (the storer is built with the speaker read's), so that is its bound.
    store = any(write.action is RepairAction.STORE for write in plan.writes)
    action = RepairAction.STORE if store else RepairAction.ADOPT
    bound = None if run.ports is None else run.ports.call_budget_s(action)
    fallback_s = run.read_budget_s if store else run.service_budget_s
    call_budget_s = fallback_s if bound is None else bound
    return repair_reserve_s(
        waves=speaker_waves(plan.account_devices, max_parallel=run.max_parallel),
        read_budget_s=run.read_budget_s,
        service_budget_s=run.service_budget_s,
        writes=RepairWrites(slots=len(plan.writes), call_budget_s=call_budget_s, gap_s=STORE_GAP_S if store else 0.0),
        settle_s=run.settle_s,
    )


def _reread(plan: RepairPlan, run: AccountRepairRun) -> dict[str, SpeakerReading]:
    # One read of each address with its copy, whichever speakers the box there answers for.
    groups = by_address(tuple(dict.fromkeys(plan.account_devices)))

    def reread(group: tuple[DeviceRef, ...]) -> tuple[SpeakerReading, ...]:
        return read_address(run.site, group, service_up=True)

    with ThreadPoolExecutor(max_workers=max(1, min(run.max_parallel, len(groups)))) as pool:
        readings = list(chain.from_iterable(pool.map(reread, groups)))
    return {reading.device.device_id: reading for reading in readings}


def _live(
    plan: RepairPlan, run: AccountRepairRun, repairs: AccountRepairs, *, ports: AccountRepairPorts, reread: _Reread
) -> AccountRepairResult:
    begun = repairs.begun(plan, at=reread.at)
    run.save(begun)
    attempts: list[AdoptAttempt] = []
    for write in plan.writes:
        if attempts and write.action is RepairAction.STORE:
            ports.wait(STORE_GAP_S)
        attempts.append(ports.send(write))
        if not attempts[-1].ok:
            break
    unwritten = _wrote_nothing(attempts)
    if unwritten is not None:
        return _put_back(plan, run, repairs, unwritten=unwritten, reread=reread)
    ports.wait(run.settle_s)
    done = tuple(attempt.write for attempt in attempts if attempt.ok)
    detail = _written(plan, run, done, done=True)
    if not attempts[-1].ok:
        detail = f"{detail}; stopped at button {attempts[-1].write.slot}: {attempts[-1].detail}"
    # An adopt that failed after one that may have written wrote nothing; an answer that says
    # nothing may have written.
    sent = tuple(attempt.write for attempt in attempts if attempt.may_have_written)
    outcome = _outcome(plan, RepairResult.NOT_VERIFIED, sent=sent, reread=reread, detail=detail)
    return _ended(plan, begun, outcome, reread=reread.whole)


def _wrote_nothing(attempts: list[AdoptAttempt]) -> _Unwritten | None:
    # The last adopt and its failure when no adopt may have reached the copy; None when one may
    # have, or the last adopt names no failure.
    last = attempts[-1]
    if any(attempt.may_have_written for attempt in attempts) or last.failure is None:
        return None
    return _Unwritten(last=last, failure=last.failure)


def _put_back(
    plan: RepairPlan, run: AccountRepairRun, prior: AccountRepairs, *, unwritten: _Unwritten, reread: _Reread
) -> AccountRepairResult:
    # No adopt can have changed the copy: the attempt keeps nothing lasting. The record is put
    # back as it was before the write-ahead (none, when there was none), so no window starts and
    # nothing is reported; the refusal's line names the failure's class. Nothing settles either.
    run.save(prior)
    where = (
        f"{plan.target.name}'s buttons" if plan.kind is FindingKind.SHORT else f"account {_ending(plan, run)}'s copy"
    )
    failure, last = unwritten.failure, unwritten.last
    detail = f"nothing written to {where}: {failure.value} at button {last.write.slot}: {last.detail}"
    refusal = Refusal(RefusalReason.NOTHING_WRITTEN, plan.target.device_id, detail)
    level = logging.WARNING if failure in _ANSWERED_NO else logging.INFO
    return _ended(plan, prior, _refusal_outcome(plan, refusal, at=reread.at), reread=reread.whole, level=level)


def _outcome(
    plan: RepairPlan, result: RepairResult, *, sent: tuple[RepairWrite, ...], reread: _Reread, detail: str
) -> RepairOutcome:
    # Every speaker of the account is pending, each once, when anything may have been written:
    # the next regular pass judges them all. A dry run writes nothing and leaves nothing to judge.
    pending = tuple(sorted({device.device_id for device in plan.account_devices}))
    unverified = pending if result is RepairResult.NOT_VERIFIED and sent else ()
    return RepairOutcome(
        plan=plan,
        result=result,
        refusal=None,
        sent=sent,
        before=reread.readings,
        after={},
        unverified=unverified,
        at=reread.at,
        detail=detail,
    )


def _refusal_outcome(plan: RepairPlan, refusal: Refusal, *, at: int) -> RepairOutcome:
    return RepairOutcome(
        plan=plan,
        result=RepairResult.REFUSED,
        refusal=refusal,
        sent=(),
        before={},
        after={},
        unverified=(),
        at=at,
        detail=f"{refusal.reason.value}: {refusal.detail}",
    )


def _ended(
    plan: RepairPlan,
    repairs: AccountRepairs,
    outcome: RepairOutcome,
    *,
    reread: Mapping[str, SpeakerReading] | None,
    level: int = logging.INFO,
) -> AccountRepairResult:
    logger.log(
        level,
        "account repair from %s (%s): %s, %s",
        plan.target.name,
        plan.target.device_id,
        outcome.result.value,
        outcome.detail,
        extra={"account_repair_target": plan.target.device_id, "account_repair_result": outcome.result.value},
    )
    return AccountRepairResult(repairs=repairs.recorded(outcome), outcome=outcome, reread=reread)


def _ending(plan: RepairPlan, run: AccountRepairRun) -> str:
    return shortened_account(plan.account, width=run.ending_width)


def _written(plan: RepairPlan, run: AccountRepairRun, writes: tuple[RepairWrite, ...], *, done: bool = False) -> str:
    # What the writes do, as the dry run says it would and the live run says it did. A store names
    # the speaker and where each button's bytes came from; an adopt the account's copy.
    if plan.kind is not FindingKind.SHORT:
        verb = "adopted" if done else "adopt"
        return f"{verb} {_buttons(writes)} into account {_ending(plan, run)}'s copy"
    verb = "stored" if done else "store"
    return f"{verb} {_buttons(writes)} on {plan.target.name} of account {_ending(plan, run)}{_sources(plan, writes)}"


def _sources(plan: RepairPlan, writes: tuple[RepairWrite, ...]) -> str:
    own = tuple(write for write in writes if write.slot not in plan.from_peers)
    peers = tuple(write for write in writes if write.slot in plan.from_peers)
    said = [f"{_buttons(own)} from its own copy"] if own else []
    said += [f"{_buttons(peers)} from the other speakers"] if peers else []
    return f" ({'; '.join(said)})" if said else ""


def _buttons(writes: tuple[RepairWrite, ...]) -> str:
    slots = [str(write.slot) for write in writes]
    if not slots:
        return "nothing"
    return f"button {slots[0]}" if len(slots) == 1 else f"buttons {', '.join(slots)}"
