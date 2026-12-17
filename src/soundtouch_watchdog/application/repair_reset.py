"""``repair-reset``: turn automatic account and wedge repair back on, under the state lock.

``repair-reset`` is a writer of the state file beside ``serve`` and ``accept``, so it follows
their rules: the store it is given may not create the state file, so one run as another user than
``serve``, or against another state directory, is refused before it takes the lock; it holds the
state lock from its load to its save, waits for a pass that holds it (saying so once), no longer
than ``accept`` waits (:func:`~.pass_guard.lock_wait_bound`), in slices a stop ends; and once it
holds the lock it runs under the pass deadline (:class:`~.pass_guard.PassGuard`), so a hung save
cannot keep the lock from ``serve``. Without the lock, a reset that loaded the state before a pass
saved its write-ahead record would write its stale copy over that record.

It clears only the latch that stood when it loaded the state, releases every speaker a POWER press
that did not clear it holds (:meth:`~..domain.account_repair.AccountRepairs.holds_released`), and
removes no record, so a repair's window still holds its account or speaker and a speaker still
pending is still judged by the next pass that reads it. Then, as a pass and ``repair`` do under the
lock, it turns a repair the file holds as in progress interrupted
(:meth:`~..domain.account_repair.AccountRepairs.interrupted`): no process holds the lock, so none is
running it. That repair may have written and was never judged, so the latch its interruption sets
stays, as when a pass finds it: a person reads the interrupted repair's report first and runs
``repair-reset`` again. A reset run to clear another latch never clears this one by accident. It
saves only when it changed something.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .pass_guard import command_held
from .watch_pass import pass_ending_width

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ..domain.account_repair import OpenPress, OpenRepair, RepairLatch
    from ..domain.wedge_repair import WedgeRecord
    from .pass_guard import DeadlineBudget, ProcessDeadline
    from .ports import Now, StateStore

__all__ = ["ResetConfig", "ResetOutcome", "ResetRequest", "run_repair_reset"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ResetConfig:
    """What ``repair-reset`` runs on, from the settings, and how its deadline ends the process.

    Attributes:
        budget: The pass deadline, whose base length bounds the run under the lock.
        lock_wait_s: The most the wait for the state lock lasts, as ``accept``'s.
        ending_chars: The fewest last characters of an account id the latch and the output show.
        deadline: The deadline's timer factory and exit function (``os._exit(70)`` in production).
    """

    budget: DeadlineBudget
    lock_wait_s: float
    ending_chars: int
    deadline: ProcessDeadline


@dataclass(frozen=True, slots=True, kw_only=True)
class ResetRequest:
    """Who asked, and the clock that says when.

    Attributes:
        by: Who ran the reset, as the log line and the output name them: a name the caller gives,
            not proof of who ran it.
        clock: Read once, under the lock and after the wait for it: the reset's time, the time
            its output and log line name, and the time a repair it finds in progress is latched
            interrupted at, is the time it loaded the state.
        on_wait: Told once, with the lock file, when the lock is held elsewhere; ``None`` says nothing.
        stopping: Whether a stop was asked for: the lock wait gives up between two slices.
            ``None``: never stopped.
    """

    by: str
    clock: Now
    on_wait: Callable[[Path], None] | None = None
    stopping: Callable[[], bool] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ResetOutcome:
    """What one ``repair-reset`` found and did.

    Attributes:
        state_path: The state file it used.
        cleared: The latch it cleared, the one that stood when it loaded the state; ``None`` when
            account repair was not latched off then.
        interrupted: Every repair it found in progress and turned interrupted, in account order,
            with every speaker of its account.
        interrupted_presses: Every POWER press it found in progress and turned interrupted, in
            device id order.
        released: Every speaker a press that did not clear it held, which it released: its device
            id and that press's record, as loaded.
        latched: The latch those interruptions set, which stays until the next reset; ``None``
            when it found no repair in progress.
        ending_width: How many last characters of an account id the latch names and the output
            shows: one width for every account, sized over the state as a pass sizes it.
        by: Who ran it.
        at: When: the clock as it loaded the state under the lock.
        saved: It changed the state file.
    """

    state_path: Path
    cleared: RepairLatch | None
    interrupted: tuple[OpenRepair, ...]
    interrupted_presses: tuple[OpenPress, ...]
    released: tuple[tuple[str, WedgeRecord], ...]
    latched: RepairLatch | None
    ending_width: int
    by: str
    at: int
    saved: bool


def run_repair_reset(store: StateStore, *, config: ResetConfig, request: ResetRequest) -> ResetOutcome:
    """Clear the latch that stood when the reset began and release every held speaker, under the state lock.

    See the module.

    Args:
        store: The state store; one that may not create the state file.
        config: The deadline, the lock-wait bound and the shortest account ending.
        request: Who, when, what to say while waiting, and whether a stop was asked for.

    Returns:
        What it cleared, released, turned interrupted and left latched, and whether it saved.

    Raises:
        StateFileMissingError: No state file (or directory): only ``serve`` creates it.
        StateFileForeignOwnerError: Another user owns the state file (POSIX): run as ``serve``'s user.
        StateFileUnreadableError: This user may not reach the state file.
        StateFileCorruptError: The state file is corrupt; ``serve`` moves it aside.
        StateLockBusyError: The lock stayed held past ``config.lock_wait_s``; nothing was changed.
        StateLockWaitStoppedError: A stop was asked for while waiting; nothing was changed.
    """
    with command_held(store, config=config, request=request):
        return _reset_held(store, config=config, request=request)


def _reset_held(store: StateStore, *, config: ResetConfig, request: ResetRequest) -> ResetOutcome:
    prior = store.load()
    # Read with the load, as repair reads its time under the lock: a time read before the wait
    # could be earlier than a repair another holder began meanwhile, which it would then latch.
    now = request.clock()
    repairs = prior.account_repairs
    width = pass_ending_width(prior, shortest=config.ending_chars)
    # The latch that stood when the reset began is cleared first, so the latch a repair found in
    # progress sets now is the one left: that repair may have written and was never judged.
    after = repairs.latch_reset().holds_released().interrupted(now=now, ending_chars=width)
    saved = after != repairs
    if saved:
        store.save(dataclasses.replace(prior, account_repairs=after))
    return ResetOutcome(
        state_path=store.path,
        cleared=repairs.latch,
        interrupted=repairs.in_progress(),
        interrupted_presses=repairs.presses_in_progress(),
        released=repairs.held_speakers(),
        latched=after.latch,
        ending_width=width,
        by=request.by,
        at=now,
        saved=saved,
    )
