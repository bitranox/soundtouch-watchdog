"""``accept``: make the owner's deliberate change the last-known-good, under the state lock.

``accept`` is the second writer of the state file after ``serve``, so it follows the same rules
(plan decisions 5 and 6). It holds the state lock from its first read to its save, so a pass and
an ``accept`` never interleave; it waits for a pass that holds the lock, tells the caller it waits
(``StateStore.lock(on_wait=...)``), and waits no longer than a pass on a site read in one wave may
hold the lock (:func:`~.pass_guard.lock_wait_bound`), in slices a stop ends: before it holds the
lock it knows nothing of the site, so it cannot size the wait to it as ``serve`` does. Once it
holds the lock it runs under the pass deadline (:class:`~.pass_guard.PassGuard`, the same guard
``serve`` uses), grown with the waves it reads, so a hung read cannot keep the lock from
``serve``: the deadline ends the process with exit 70, and ``serve``'s waits cover that grown
deadline. The store it is given may not create the state file, so an ``accept`` run as another
user than ``serve``, or against another state directory, is refused before it takes the lock or
reads anything; a dry run takes the lock exactly like a saving run (never a lock-free read), and
simply does not call ``save``.

Under the lock it reads the site the way a pass does (:func:`~.site.read_site`, every speaker with
a last-known-good read at its last address when the device list does not name it), decides with
:func:`~..domain.accept.accept_site`, and saves unless the run is a dry run, nothing was decided,
or a stop was asked for while it read.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..domain.accept import accept_site
from .pass_guard import command_held
from .site import read_site
from .watch_pass import fallback_devices

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ..domain.accept import Acceptance
    from ..domain.readings import SiteReading
    from .pass_guard import DeadlineBudget, PassGuard, ProcessDeadline
    from .ports import StateStore
    from .site import SiteAccess

__all__ = ["AcceptConfig", "AcceptOutcome", "AcceptRequest", "run_accept"]


@dataclass(frozen=True, slots=True, kw_only=True)
class AcceptConfig:
    """What ``accept`` runs on, from the settings, and how its deadline ends the process.

    Attributes:
        max_parallel: Most speakers read at once.
        clock_tolerance_s: Allowed speaker clock offset, so the reading is judged as a pass
            judges it (which keys it still raises).
        budget: The pass deadline and how it grows with the site, as ``serve``'s passes have it.
        lock_wait_s: The most the wait for the state lock lasts: the pass deadline plus
            ``intervals.lock_wait_margin_s``, the bound for a site read in one wave (``accept``
            knows no site before the lock).
        deadline: The deadline's timer factory and exit function (``os._exit(70)`` in production).
    """

    max_parallel: int
    clock_tolerance_s: int
    budget: DeadlineBudget
    lock_wait_s: float
    deadline: ProcessDeadline


@dataclass(frozen=True, slots=True, kw_only=True)
class AcceptRequest:
    """What the owner asked for.

    Attributes:
        dry_run: Decide and report, save nothing.
        on_wait: Told once, with the lock file, when the lock is held elsewhere and ``accept``
            has to wait for it; ``None`` says nothing.
        stopping: Whether a stop was asked for (SIGTERM, Ctrl-C): the lock wait gives up between
            two slices, and a run that read already saves nothing. ``None``: never stopped, and
            the lock is waited for in one piece.
    """

    dry_run: bool = False
    on_wait: Callable[[Path], None] | None = None
    stopping: Callable[[], bool] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AcceptOutcome:
    """What one ``accept`` read, decided and did.

    Attributes:
        state_path: The state file it used.
        site: What it read.
        acceptance: What it decided.
        dry_run: It was asked to save nothing.
        stopped: A stop was asked for while it read, so it saved nothing.
        saved: The decisions were written to the state file.
    """

    state_path: Path
    site: SiteReading
    acceptance: Acceptance
    dry_run: bool
    stopped: bool
    saved: bool


def run_accept(access: SiteAccess, store: StateStore, *, config: AcceptConfig, request: AcceptRequest) -> AcceptOutcome:
    """Read the site under the state lock, decide what to accept and save it; see the module.

    Args:
        access: Open connections to the site; its clock stamps every new last-known-good.
        store: The state store; one that may not create the state file.
        config: The read, the deadline and the lock-wait bound.
        request: Dry run, what to say while waiting, and whether a stop was asked for.

    Returns:
        What was read and decided, and whether it was saved.

    Raises:
        StateFileMissingError: No state file (or directory): only ``serve`` creates it.
        StateFileForeignOwnerError: Another user owns the state file (POSIX): run as ``serve``'s user.
        StateFileUnreadableError: This user may not reach the state file, it is a directory, a part of
            its path is a file, or the system refuses its name or cannot follow its path.
        StateFileCorruptError: The state file is corrupt; ``serve`` moves it aside.
        StateLockBusyError: The lock stayed held past ``config.lock_wait_s``; nothing was read.
        StateLockWaitStoppedError: A stop was asked for while waiting; nothing was read.
    """
    # A dry run takes the lock the same way a saving run does; it just never calls save.
    with command_held(store, config=config, request=request) as guard:
        return _accept_held(access, store, config=config, request=request, guard=guard)


def _accept_held(
    access: SiteAccess, store: StateStore, *, config: AcceptConfig, request: AcceptRequest, guard: PassGuard
) -> AcceptOutcome:
    prior = store.load()
    now = access.clock.now()
    site = read_site(
        access,
        max_parallel=config.max_parallel,
        probe_stations=False,
        fallback_devices=fallback_devices(prior.watch.baselines),
        progress=guard,
    )
    acceptance = accept_site(prior.watch, site, now=now, clock_tolerance_s=config.clock_tolerance_s)
    stopped = request.stopping is not None and request.stopping()
    save = acceptance.decided and not request.dry_run and not stopped
    if save:
        store.save(dataclasses.replace(prior, watch=acceptance.watch))
    return AcceptOutcome(
        state_path=store.path, site=site, acceptance=acceptance, dry_run=request.dry_run, stopped=stopped, saved=save
    )
