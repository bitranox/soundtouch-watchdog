"""``release-speaker``: release the hold a POWER press that did not clear it keeps on one speaker.

A press that did not clear its speaker holds it: the watchdog never presses it again, since POWER
is a toggle. A person restarts the speaker and then names it here; releasing a hold is that act
about one speaker, never a side effect of another command.

It is a writer of the state file beside ``serve``, ``accept``, ``repair`` and ``repair-reset`` and
follows their rules (:func:`~.pass_guard.command_held`): the store may not create the state file,
it holds the state lock from its load to its save, waits for a pass that holds it (saying so once)
no longer than ``accept`` waits, and runs under the pass deadline once it holds the lock. It
releases only the speaker named, and only when that speaker is held; the press's record stays, so
its window still counts from the press and its report is still owed until a notifier takes it. It
saves only when it released something.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .pass_guard import command_held

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ..domain.account_repair import WedgeEntry
    from .pass_guard import DeadlineBudget, ProcessDeadline
    from .ports import Now, StateStore

__all__ = ["ReleaseConfig", "ReleaseOutcome", "ReleaseRequest", "run_release_speaker"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseConfig:
    """What ``release-speaker`` runs on, from the settings, and how its deadline ends the process.

    Attributes:
        budget: The pass deadline, whose base length bounds the run under the lock.
        lock_wait_s: The most the wait for the state lock lasts, as ``accept``'s.
        deadline: The deadline's timer factory and exit function (``os._exit(70)`` in production).
    """

    budget: DeadlineBudget
    lock_wait_s: float
    deadline: ProcessDeadline


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseRequest:
    """Which speaker, who asked, and the clock that says when.

    Attributes:
        device_id: The speaker to release, by its device id in any case.
        by: Who ran it, as the log line and the output name them: a name the caller gives, not
            proof of who ran it.
        clock: Read once, under the lock and after the wait for it.
        on_wait: Told once, with the lock file, when the lock is held elsewhere; ``None`` says nothing.
        stopping: Whether a stop was asked for: the lock wait gives up between two slices.
            ``None``: never stopped.
    """

    device_id: str
    by: str
    clock: Now
    on_wait: Callable[[Path], None] | None = None
    stopping: Callable[[], bool] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseOutcome:
    """What one ``release-speaker`` found and did.

    Attributes:
        state_path: The state file it used.
        device_id: The speaker it was asked to release.
        released: That speaker and the record of the press that held it, as loaded; ``None`` when
            the speaker was not held.
        held: Every speaker held when it loaded the state, the named one included, in device id
            order: what a person can name instead when the one asked for was not held.
        by: Who ran it.
        at: When: the clock as it loaded the state under the lock.
        saved: It changed the state file.
    """

    state_path: Path
    device_id: str
    released: WedgeEntry | None
    held: tuple[WedgeEntry, ...]
    by: str
    at: int
    saved: bool


def run_release_speaker(store: StateStore, *, config: ReleaseConfig, request: ReleaseRequest) -> ReleaseOutcome:
    """Release the hold on the named speaker, under the state lock.

    See the module.

    Args:
        store: The state store; one that may not create the state file.
        config: The deadline and the lock-wait bound.
        request: Which speaker, who, when, what to say while waiting, and whether a stop was asked for.

    Returns:
        The speaker released (or ``None``), every speaker held when it began, and whether it saved.

    Raises:
        StateFileMissingError: No state file (or directory): only ``serve`` creates it.
        StateFileForeignOwnerError: Another user owns the state file (POSIX): run as ``serve``'s user.
        StateFileUnreadableError: This user may not reach the state file.
        StateFileCorruptError: The state file is corrupt; ``serve`` moves it aside.
        StateLockBusyError: The lock stayed held past ``config.lock_wait_s``; nothing was changed.
        StateLockWaitStoppedError: A stop was asked for while waiting; nothing was changed.
    """
    with command_held(store, config=config, request=request):
        prior = store.load()
        now = request.clock()
        repairs = prior.account_repairs
        held = tuple(sorted(repairs.held_speakers(), key=lambda entry: entry.device_id))
        # In any case, as repair names a speaker by its device id; released under the id the state holds.
        named = request.device_id.casefold()
        released = next((entry for entry in held if entry.device_id.casefold() == named), None)
        after = repairs if released is None else repairs.hold_released(released.device_id)
        saved = after != repairs
        if saved:
            store.save(dataclasses.replace(prior, account_repairs=after))
    return ReleaseOutcome(
        state_path=store.path,
        device_id=request.device_id,
        released=released,
        held=held,
        by=request.by,
        at=now,
        saved=saved,
    )
