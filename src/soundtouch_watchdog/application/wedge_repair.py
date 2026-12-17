"""The wedge repair's step: two reads, one POWER press, one read after it.

The guard's procedure, inside the account repair's rules (:mod:`~soundtouch_watchdog.domain.wedge_choice`
chose the speaker):

1. Read the speaker, wait ``settle_s``, read it again. Either read that does not read wedged (or
   gets no answer) ends the step ``cleared``: POWER is a toggle, and a speaker that flips out of the
   fault by itself, or was only asleep, must not be switched. A dry run's ``cleared`` record says
   so (``dry_reads``), so it never holds back the first live press.
2. On a dry run (the policy's, or no presser in :class:`WedgePorts`, which allows dry runs only)
   the step ends ``dry-run``: both reads were wedged, nothing is sent.
3. Save the write-ahead record (``in-progress``), then press POWER once, press and release. A
   process killed from here on leaves the record for the next load to turn ``interrupted``.
4. A press that provably never landed ends ``press-failed``. Otherwise wait ``settle_s`` and read
   once more (:func:`~soundtouch_watchdog.domain.wedge_repair.after_press`): a speaker that woke into
   playback ends ``woke`` and latches; anything else ends ``pressed``, for the next regular pass old
   enough to judge.

The step starts only while the repair budget covers it whole: three reads, the press and both
settles, each at its own bound.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..domain.repair_types import Refusal, RefusalReason
from ..domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult, after_press
from .repair_budget import RepairBudget

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..domain.account_repair import AccountRepairs
    from ..domain.readings import SpeakerReading
    from ..domain.wedge_choice import PressPlan
    from ..domain.wedge_repair import PressAttempt, WedgePolicy
    from .ports import Clock, KeyPresser, SpeakerReader

__all__ = ["WedgePorts", "WedgeRepairResult", "WedgeRepairRun", "press_reserve_s", "run_press"]


@dataclass(frozen=True, slots=True, kw_only=True)
class WedgePorts:
    """What a wedge step needs beyond reading: the key presser, the settle's wait and the budget's clock.

    A dry run waits its settle too: its two reads are as far apart as a live step's.

    Attributes:
        presser: Presses POWER; ``None`` runs dry runs only (``serve`` builds one only while the
            wedge repair is live).
        wait: Sleeps the settles; a test passes one that advances its clocks.
        monotonic: The clock the repair budget is measured on.
    """

    presser: KeyPresser | None = None
    wait: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic


@dataclass(frozen=True, slots=True, kw_only=True)
class WedgeRepairRun:
    """What one wedge step runs on.

    Attributes:
        policy: What the owner switched on for the wedge repair.
        budget_s: Seconds of the pass's repair budget this step may spend.
        read_budget_s: The longest one speaker read takes (``timeouts.speaker_budget_s``); a dry
            run also sizes the press it does not send by it.
        reader: Reads the speaker.
        clock: The watchdog's clock; the record's time.
        ports: The presser, the settle's wait and the budget's clock.
        save: The write-ahead save: the state with the repairs it is given.
    """

    policy: WedgePolicy
    budget_s: float
    read_budget_s: float
    reader: SpeakerReader
    clock: Clock
    ports: WedgePorts
    save: Callable[[AccountRepairs], None]


@dataclass(frozen=True, slots=True)
class WedgeRepairResult:
    """How the step ended.

    Attributes:
        repairs: The repairs after it: the speaker's record as the step ended it.
        record: That record; ``None`` when the step was refused before its first read.
        refused: Why the step did not start; ``None`` when it ran.
        left_s: Seconds of the repair budget left after it.
    """

    repairs: AccountRepairs
    record: WedgeRecord | None
    refused: Refusal | None
    left_s: float


def press_reserve_s(*, read_budget_s: float, press_budget_s: float, settle_s: float) -> float:
    """Seconds a wedge step reserves of the repair budget: three reads, the press and both settles.

    Examples:
        >>> press_reserve_s(read_budget_s=30.0, press_budget_s=30.0, settle_s=5)
        130.0
    """
    return 3 * read_budget_s + press_budget_s + 2 * settle_s


def run_press(plan: PressPlan, repairs: AccountRepairs, *, run: WedgeRepairRun) -> WedgeRepairResult:
    """Run the wedge step for ``plan``'s speaker: see the module for the order.

    Args:
        plan: The speaker :func:`~soundtouch_watchdog.domain.wedge_choice.choose_press` chose.
        repairs: The repairs as the pass holds them.
        run: What the step runs on.

    Returns:
        The repairs after the step, its record, any refusal, and the budget left.
    """
    presser = run.ports.presser
    budget = RepairBudget.after(run.budget_s, monotonic=run.ports.monotonic)
    press_budget_s = run.read_budget_s if presser is None else presser.call_budget_s
    needed = press_reserve_s(
        read_budget_s=run.read_budget_s, press_budget_s=press_budget_s, settle_s=run.policy.settle_s
    )
    if not budget.covers(needed):
        detail = f"the step needs {needed:g} s of the repair budget, {max(budget.left(), 0.0):g} s are left"
        refusal = Refusal(RefusalReason.NO_TIME, plan.device.device_id, detail)
        return WedgeRepairResult(repairs=repairs, record=None, refused=refusal, left_s=budget.left())
    record = _pressed(plan, repairs, run=run)
    return WedgeRepairResult(
        repairs=repairs.wedge_recorded(plan.device.device_id, record), record=record, refused=None, left_s=budget.left()
    )


def _pressed(plan: PressPlan, repairs: AccountRepairs, *, run: WedgeRepairRun) -> WedgeRecord:
    at = run.clock.now()
    wait = run.ports.wait
    # A dry-run policy sends no key, as a step given no presser cannot: both are a dry run.
    presser = None if run.policy.dry_run else run.ports.presser
    for read in (1, 2):
        if read == 2:  # noqa: PLR2004 - the second of the two reads
            wait(run.policy.settle_s)
        if not _wedged(run.reader.read(plan.device)):
            detail = f"read {read} before the press did not read wedged"
            # A dry run's cleared step must never hold back the first live press: the record says so.
            return _record(plan, at, WedgeResult.CLEARED, detail, dry_reads=presser is None)
    if presser is None:
        return _record(plan, at, WedgeResult.DRY_RUN, "both reads were wedged; a dry run sends no key")
    run.save(repairs.wedge_recorded(plan.device.device_id, _record(plan, at, WedgeResult.IN_PROGRESS, "")))
    attempt = presser.press_power(plan.device)
    if not attempt.may_have_pressed:
        return _record(plan, at, WedgeResult.PRESS_FAILED, attempt.detail)
    wait(run.policy.settle_s)
    return _after(plan, at, attempt, run.reader.read(plan.device), settle_s=run.policy.settle_s)


def _wedged(reading: SpeakerReading) -> bool:
    resolved = reading.resolved()
    return resolved.reachable and resolved.info is not None and resolved.wedged


#: What the speaker was read as after the press, for the record's detail.
_SAID = {
    AfterPress.UNREAD: "did not answer the read",
    AfterPress.STILL_WEDGED: "still reads wedged",
    AfterPress.STANDBY: "reads standby",
    AfterPress.PLAYING: "plays a source of its own",
    AfterPress.ZONE: "plays another speaker's stream: the house zone",
}


def _after(plan: PressPlan, at: int, attempt: PressAttempt, reading: SpeakerReading, *, settle_s: int) -> WedgeRecord:
    resolved = reading.resolved()
    after = after_press(resolved)
    # The zone's speaker is kept by device id and named by the report, from the names it holds then.
    zone = resolved.playing.device_id if after is AfterPress.ZONE and resolved.playing is not None else ""
    detail = f"POWER pressed ({attempt.detail}); {settle_s} s later the speaker {_SAID[after]}"
    result = WedgeResult.WOKE if after.latches else WedgeResult.PRESSED
    return WedgeRecord(
        at=at,
        name=plan.device.name,
        account=plan.account,
        result=result,
        after=after,
        playing_device=zone,
        detail=detail,
    )


def _record(plan: PressPlan, at: int, result: WedgeResult, detail: str, *, dry_reads: bool = False) -> WedgeRecord:
    return WedgeRecord(
        at=at, name=plan.device.name, account=plan.account, result=result, detail=detail, dry_reads=dry_reads
    )
