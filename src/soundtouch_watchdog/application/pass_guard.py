"""What bounds one pass in time: the wall-clock deadline and the bounded wait for the state lock.

A pass that runs past its deadline ends the process with exit 70 (plan decision 8): a name lookup
is outside every HTTP timeout, and systemd or compose restarts a process that exited, never one
that hangs. The deadline is a timer that dumps every thread's traceback (so the journal says where
it hung) and then calls ``os._exit(70)``; both the timer factory and the exit function are
injectable, so a test drives the mechanism without ending the test process.

The deadline is a budget of the pass's WORKING time, never of its lock waits: it
is armed once the pass holds the state lock, runs through the read and the delivery, is paused
over the delivery re-lock wait and re-armed with what is left once that lock is held, and is
closed however the pass ends. So another holder of the lock (``accept``, a repair command) can
delay a pass but never push it into exit 70, while a hung lookup in any working phase still ends
the process. Work done outside the lock arms the deadline itself (:meth:`PassGuard.working`): a
message or a ping sent after a lock wait that gave up (the start's read, a skipped pass, the save
of a failing count) runs under it too, though no wait re-armed it. Before the delivery the
deadline is extended by what the notifiers may take (:meth:`PassGuard.extend`): a slow notifier
spends its own budget, never the read's, so the deadline cannot fire before every notifier was
tried.

Every wait for the lock is bounded by the pass deadline, scaled to the site as the waiter knows
it, plus ``intervals.lock_wait_margin_s`` (:func:`lock_wait_bound` of
:meth:`DeadlineBudget.scaled_s`): the longest one bounded holder keeps it. The holders (a
``serve`` pass, an ``accept``) read the same site, so each works at most the scaled deadline of
that site; a waiter that knows the site takes more waves than one
(``serve``, from the speakers the state it read at start holds, then from the reads of its own
passes) waits correspondingly longer, and one that knows no site yet (``serve``'s read of the state
at start, an ``accept`` before it holds the lock) waits the one-wave bound. A speaker added
since ``serve``'s last pass is missing from the count a restart seeds from the state, so the first
wait after that restart can give up early: that costs a skipped pass, never a wrong alert. A queue of
holders can outlast that (``flock`` is not fair); the wait then gives up, which costs a skipped
pass or a re-sent message, never a hang. A guard given a stop waits in slices of
:data:`LOCK_WAIT_SLICE_S` and gives up between two once the stop is set
(:class:`~..domain.errors.StateLockWaitStoppedError`), so ``serve`` answers SIGTERM within a slice
of a lock wait instead of after the whole bound, however long that bound is.

What a deadline does once spent never waits on the dump it writes: the traceback of every thread
is written by a helper thread, and the process exits once it finished or after
:data:`DUMP_BOUND_S`, whichever comes first. A stalled journal (a full stderr pipe) or a writer
lock the hung thread holds must not keep a process alive that nothing would restart.

The budget scales with the site (Task 15a's choice, over one deadline per phase): the configured
``pass_deadline_s`` covers the service calls, one wave of speaker reads and one wave of stream
probes, which the settings check it outlasts; a site read in more waves than one (more speakers,
or streams, than ``max_parallel``) adds one wave's budget per extra wave, as soon as the pass
knows how many it reads (:meth:`PassGuard.speakers_planned`). A per-phase deadline would reset at
each phase and still not grow with the speakers inside the read phase, where a large site's time
goes; one scaled budget grows exactly there and keeps the "remaining budget" M3 re-arms with.
"""

from __future__ import annotations

import contextlib
import faulthandler
import os
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Protocol

from ..domain.errors import StateLockBusyError, StateLockTimeoutError, StateLockWaitStoppedError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from contextlib import AbstractContextManager
    from pathlib import Path

    from .ports import StateStore

__all__ = [
    "DUMP_BOUND_S",
    "EXIT_PAST_DEADLINE",
    "LOCK_WAIT_SLICE_S",
    "DeadlineBudget",
    "DeadlineTimer",
    "LockWait",
    "LockedCommandConfig",
    "LockedCommandRequest",
    "PassDeadline",
    "PassGuard",
    "ProcessDeadline",
    "SaidOnce",
    "SiteWaves",
    "StateLock",
    "StopSizing",
    "TimerFactory",
    "command_held",
    "daemon_timer",
    "lock_wait_bound",
]

#: The exit code of a process whose pass ran past its deadline (EX_SOFTWARE, sysexits.h).
EXIT_PAST_DEADLINE = 70
#: The longest one attempt at the lock lasts when a stop can end the wait: how late a stop is seen.
LOCK_WAIT_SLICE_S = 1.0
#: The longest a spent deadline waits for its traceback dump before it exits anyway.
DUMP_BOUND_S = 5.0
_PAST_DEADLINE_LINE = b"soundtouch-watchdog: the pass ran past its deadline; every thread follows, then exit 70\n"


class DeadlineTimer(Protocol):
    """A one-shot timer: ``threading.Timer`` in production, a recording double in tests."""

    def start(self) -> None:
        """Start counting down; the action runs once the interval passed."""
        ...

    def cancel(self) -> None:
        """Stop the timer; its action never runs."""
        ...


class TimerFactory(Protocol):
    """Builds a timer that runs ``action`` once ``interval`` seconds have passed."""

    def __call__(self, interval: float, action: Callable[[], None]) -> DeadlineTimer: ...


class StateLock(Protocol):
    """Hold the state lock for a ``with`` block (``StateStore.lock``, or a test's wrapper of it)."""

    def __call__(self, *, timeout_s: float | None) -> AbstractContextManager[None]: ...


def daemon_timer(interval: float, action: Callable[[], None]) -> threading.Timer:
    """The production timer: a daemon ``threading.Timer``, so a stopped serve never waits on it."""
    timer = threading.Timer(interval, action)
    timer.daemon = True
    return timer


def lock_wait_bound(pass_deadline_s: float, *, margin_s: float) -> float:
    """How long a wait for the state lock lasts: a holder's deadline plus the configured margin.

    A holder bounded by the same deadline has let go after ``margin_s`` more, unless it is itself
    stuck past it (``intervals.lock_wait_margin_s``).

    Given the configured pass deadline it is the bound for a site read in one wave; a
    :class:`PassGuard` adds the budget of every further wave of the site it knows, so each of its
    waits is ``lock_wait_bound`` of the SCALED deadline (:meth:`DeadlineBudget.scaled_s`).

    Examples:
        >>> lock_wait_bound(300, margin_s=30)
        330
    """
    return pass_deadline_s + margin_s


@dataclass(frozen=True, slots=True, kw_only=True)
class LockWait:
    """How a guard waits for the state lock: which lock, how long on a site read in one wave, and whether to stop.

    Attributes:
        lock: The state lock.
        wait_s: The most seconds an acquisition waits on a site read in one wave
            (:func:`lock_wait_bound` of the configured pass deadline); the guard adds the budget of
            every further wave of the site it knows. ``None`` waits as long as it takes (a command
            that says it is waiting, never ``serve``).
        stopping: Whether a stop was asked for. Given one, every acquisition waits in slices of
            :data:`LOCK_WAIT_SLICE_S` and gives up between two once it answers ``True``;
            without one it waits in one piece (the lock's ``on_wait`` then speaks once).
    """

    lock: StateLock
    wait_s: float | None
    stopping: Callable[[], bool] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SiteWaves:
    """How many waves of parallel reads a site takes, as far as the one asking knows.

    A site nobody read yet counts one wave of each: the configured pass deadline already covers
    one.

    Attributes:
        speakers: Waves of speaker reads (addresses, ``max_parallel`` at a time).
        streams: Waves of stream probes, as the latest pass that probed them planned.
    """

    speakers: int = 1
    streams: int = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class StopSizing:
    """The longest stop of ``serve`` under a configuration, and the site it was sized for.

    ``install-service`` sizes the unit's ``TimeoutStopSec`` from it and says what site it assumed:
    a site larger than :attr:`site` can make a stop run past the timeout.

    Attributes:
        latency_s: Seconds from the stop to ``serve``'s exit, at worst.
        site: The waves of speaker reads and stream probes it was sized for.
        speakers_in_state: The speakers the state knows (``serve`` reads at least these); 0 when
            there is no state, or it knows none.
    """

    latency_s: float
    site: SiteWaves
    speakers_in_state: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class DeadlineBudget:
    """How long a pass may work, growing with the waves of reads the site needs.

    Attributes:
        base_s: The configured pass deadline: the service calls, one wave of speakers, one wave of
            streams, and the saves. A pass with a message gets the notifiers' budgets on top of
            it before it delivers (:meth:`PassGuard.extend`).
        speaker_wave_s: One more wave of speakers: a speaker read and its stored presets.
        stream_wave_s: One more wave of stream probes.
    """

    base_s: float
    speaker_wave_s: float
    stream_wave_s: float

    def extra_for(self, *, speaker_waves: int = 0, stream_waves: int = 0) -> float:
        """Seconds to add for the waves beyond the first of each kind.

        Examples:
            >>> DeadlineBudget(base_s=300, speaker_wave_s=60, stream_wave_s=15).extra_for(speaker_waves=3)
            120
        """
        return max(0, speaker_waves - 1) * self.speaker_wave_s + max(0, stream_waves - 1) * self.stream_wave_s

    def scaled_s(self, site: SiteWaves) -> float:
        """The most a holder of the state lock works on a site read in ``site``'s waves.

        Examples:
            >>> DeadlineBudget(base_s=300, speaker_wave_s=60, stream_wave_s=15).scaled_s(SiteWaves(speakers=3))
            420
        """
        return self.base_s + self.extra_for(speaker_waves=site.speakers, stream_waves=site.streams)


def _dump_every_thread() -> None:
    # The process's own stderr (the journal under systemd), written to its file descriptor: the
    # Python stream above it takes a lock the hung thread may hold mid-write. A write can still
    # block on a full pipe; expire() does not wait for it past DUMP_BOUND_S.
    stream = sys.__stderr__
    if stream is None:
        return
    with contextlib.suppress(OSError, ValueError):
        descriptor = stream.fileno()
        os.write(descriptor, _PAST_DEADLINE_LINE)
        faulthandler.dump_traceback(file=descriptor, all_threads=True)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProcessDeadline:
    """How a deadline ends the process; production defaults, each one injectable.

    Attributes:
        timers: Builds the one-shot timer; a daemon ``threading.Timer``.
        exit_process: Ends the process with the code it is given; ``os._exit``, which no
            ``finally`` and no handler can delay, since the thread it would wait for is the hung one.
        monotonic: The clock working time is measured on.
        dump: Writes every thread's traceback where the service manager keeps it.
        dump_bound_s: The longest :meth:`expire` waits for ``dump`` before it exits anyway.
    """

    timers: TimerFactory = daemon_timer
    exit_process: Callable[[int], None] = os._exit
    monotonic: Callable[[], float] = field(default=time.monotonic)
    dump: Callable[[], None] = _dump_every_thread
    dump_bound_s: float = DUMP_BOUND_S

    def budget(self, seconds: float) -> PassDeadline:
        """A deadline of ``seconds`` of working time, not yet running.

        Examples:
            >>> ProcessDeadline().budget(300).remaining_s
            300.0
        """
        return PassDeadline(seconds, process=self)

    def expire(self) -> None:
        """What a timer does once a budget is spent: dump every thread, then exit 70.

        The dump runs on a daemon thread of its own and is waited for at most ``dump_bound_s``:
        a dump that blocks (a full stderr pipe, a writer lock the hung thread holds) delays the
        exit by that bound, never for good.
        """
        try:
            dumper = threading.Thread(target=self.dump, name="deadline-dump", daemon=True)
            dumper.start()
            dumper.join(self.dump_bound_s)
        finally:
            self.exit_process(EXIT_PAST_DEADLINE)


class PassDeadline:
    """One pass's budget of working time; see the module for when it runs.

    Only the thread running the pass calls its methods; the timer's own thread only expires it.

    Args:
        budget_s: Seconds of working time.
        process: How the timer is made and how it ends the process.
    """

    def __init__(self, budget_s: float, *, process: ProcessDeadline) -> None:
        """Hold the budget; no timer runs yet."""
        self._budget_s = budget_s
        self._process = process
        self._used_s = 0.0
        self._since: float | None = None
        self._timer: DeadlineTimer | None = None
        self._closed = False

    @property
    def remaining_s(self) -> float:
        """Working time left; below zero once spent."""
        running = 0.0 if self._since is None else self._process.monotonic() - self._since
        return self._budget_s - self._used_s - running

    def resume(self) -> None:
        """Arm the timer with the working time left; nothing while running or once closed."""
        if self._closed or self._timer is not None:
            return
        self._since = self._process.monotonic()
        timer = self._process.timers(max(0.0, self._budget_s - self._used_s), self._process.expire)
        self._timer = timer
        timer.start()

    def pause(self) -> None:
        """Cancel the timer and book the working time it ran; nothing while paused."""
        timer, since = self._timer, self._since
        if timer is None or since is None:
            return
        timer.cancel()
        self._timer, self._since = None, None
        self._used_s += self._process.monotonic() - since

    def extend(self, extra_s: float) -> None:
        """Add ``extra_s`` to the budget; a running timer is re-armed with the longer rest."""
        if extra_s <= 0:
            return
        running = self._timer is not None
        self.pause()
        self._budget_s += extra_s
        if running:
            self.resume()

    def close(self) -> None:
        """Cancel the timer for good; called in a ``finally`` however the pass ended."""
        self.pause()
        self._closed = True


class PassGuard:
    """How a pass holds the state lock: a bounded wait, and the deadline paused over it.

    One guard serves one pass: its first acquisition, its delivery re-lock, and the record of a
    pass that failed. The pass calls :meth:`speakers_planned` and :meth:`streams_planned` once it
    knows the waves it reads, so the deadline grows with the site, and :meth:`extend` before it
    delivers, by what the notifiers may take.

    Args:
        wait: The state lock and how its acquisitions wait. Every further wave of the site the
            guard knows adds that wave's budget to ``wait.wait_s``, so the wait covers the scaled
            deadline of the longest holder.
        deadline: The pass's deadline.
        budget: How the deadline, and so the wait, grows with the waves; ``None`` keeps both fixed.
        site: The waves the site took when last read (``serve``'s previous pass, or before its
            first the speakers its start read in the state); one of each when not known. The
            guard learns the waves its own read plans (:attr:`site`).
    """

    def __init__(
        self, *, wait: LockWait, deadline: PassDeadline, budget: DeadlineBudget | None, site: SiteWaves | None = None
    ) -> None:
        """Keep the collaborators."""
        self._lock = wait.lock
        self._wait_s = wait.wait_s
        self._deadline = deadline
        self._budget = budget
        self._stopping = wait.stopping
        self._site = site if site is not None else SiteWaves()

    @property
    def site(self) -> SiteWaves:
        """The waves the site takes, as this guard knows them now: its own read's once it planned them."""
        return self._site

    def _bound_s(self) -> float | None:
        if self._wait_s is None or self._budget is None:
            return self._wait_s
        return self._wait_s + self._budget.extra_for(speaker_waves=self._site.speakers, stream_waves=self._site.streams)

    @contextmanager
    def hold(self) -> Generator[None]:
        """Hold the state lock for the ``with`` block, waiting at most the bound, the deadline paused.

        The deadline runs on after the release: what follows (the delivery) is working time too.

        Raises:
            StateLockBusyError: The lock stayed held past the bound; nothing was read or written.
            StateLockWaitStoppedError: A stop was asked for during the wait; nothing was read or written.
        """
        self._deadline.pause()
        held = ExitStack()
        if self._stopping is None:
            self._enter_whole(held)
        else:
            self._enter_in_slices(held, stopping=self._stopping)
        with held:
            self._deadline.resume()
            yield

    def _enter_whole(self, held: ExitStack) -> None:
        try:
            held.enter_context(self._lock(timeout_s=self._bound_s()))
        except StateLockTimeoutError as exc:
            raise StateLockBusyError(exc.lock_path, timeout_s=exc.timeout_s) from None

    def _enter_in_slices(self, held: ExitStack, *, stopping: Callable[[], bool]) -> None:
        # A failed attempt waited its whole slice, so the slices add up to the wait: no clock is
        # read, and a lock double that refuses at once still ends after the bound's worth.
        bound = left = self._bound_s()
        while True:
            attempt = LOCK_WAIT_SLICE_S if left is None else min(LOCK_WAIT_SLICE_S, left)
            refused = self._try_enter(held, timeout_s=attempt)
            if refused is None:
                return
            left = None if left is None else left - attempt
            if left is not None and left <= 0:
                raise StateLockBusyError(refused.lock_path, timeout_s=bound or 0)
            if stopping():
                raise StateLockWaitStoppedError(refused.lock_path)

    def _try_enter(self, held: ExitStack, *, timeout_s: float) -> StateLockTimeoutError | None:
        try:
            held.enter_context(self._lock(timeout_s=timeout_s))
        except StateLockTimeoutError as exc:
            return exc
        return None

    def extend(self, extra_s: float) -> None:
        """Give the pass ``extra_s`` more working time (the notifiers' budgets, before delivery)."""
        self._deadline.extend(extra_s)

    def working(self) -> None:
        """Run the deadline for work outside the lock: a delivery, a report, a ping.

        A wait that gave up (:class:`~..domain.errors.StateLockBusyError`) leaves the deadline
        paused, and so does a pass that never reached the lock; what the pass sends next must still
        end at exit 70 if it hangs. Nothing changes while the deadline runs or once it is closed.
        """
        self._deadline.resume()

    def speakers_planned(self, waves: int) -> None:
        """The pass reads its speakers in ``waves`` waves; more than one extends the deadline."""
        self._site = replace(self._site, speakers=waves)
        if self._budget is not None:
            self._deadline.extend(self._budget.extra_for(speaker_waves=waves))

    def streams_planned(self, waves: int) -> None:
        """The pass probes its streams in ``waves`` waves; more than one extends the deadline."""
        self._site = replace(self._site, streams=waves)
        if self._budget is not None:
            self._deadline.extend(self._budget.extra_for(stream_waves=waves))


class SaidOnce:
    """Passes the first call on and swallows the rest: the lock wait is tried in slices.

    Args:
        say: What to tell, with the lock file; ``None`` says nothing.
    """

    def __init__(self, say: Callable[[Path], None] | None) -> None:
        self._say = say
        self._said = False

    def __call__(self, lock_path: Path) -> None:
        if self._say is None or self._said:
            return
        self._said = True
        self._say(lock_path)


class LockedCommandConfig(Protocol):
    """What a command that writes the state file is bound by: its deadline and its lock-wait bound."""

    @property
    def budget(self) -> DeadlineBudget:
        """The pass deadline, whose base length bounds the run under the lock."""
        ...

    @property
    def lock_wait_s(self) -> float:
        """The most the wait for the state lock lasts."""
        ...

    @property
    def deadline(self) -> ProcessDeadline:
        """The deadline's timer factory and exit function."""
        ...


class LockedCommandRequest(Protocol):
    """What the caller of such a command says while it waits, and whether a stop was asked for."""

    @property
    def on_wait(self) -> Callable[[Path], None] | None:
        """Told once, with the lock file, when the lock is held elsewhere."""
        ...

    @property
    def stopping(self) -> Callable[[], bool] | None:
        """Whether a stop was asked for; ``None``: never stopped."""
        ...


@contextmanager
def command_held(
    store: StateStore, *, config: LockedCommandConfig, request: LockedCommandRequest
) -> Generator[PassGuard]:
    """Hold the state lock for a command that writes the state file, under the pass deadline.

    The one way ``accept``, ``repair`` and ``repair-reset`` take the lock: the wait is bounded by
    ``config.lock_wait_s`` and said once (:class:`SaidOnce`), a stop ends it between two slices,
    the deadline runs only while the lock is held, and it is closed however the block ends, so no
    deadline outlives the command.

    Args:
        store: The state store whose lock is held.
        config: The deadline and the lock-wait bound.
        request: What to say while waiting, and whether a stop was asked for.

    Yields:
        The guard holding the lock: the progress a site read under it reports to.

    Raises:
        StateLockBusyError: The lock stayed held past the bound; nothing was read or written.
        StateLockWaitStoppedError: A stop was asked for during the wait; nothing was read or written.
    """
    deadline = config.deadline.budget(config.budget.base_s)
    said = SaidOnce(request.on_wait)

    def lock(*, timeout_s: float | None) -> AbstractContextManager[None]:
        return store.lock(timeout_s=timeout_s, on_wait=said)

    wait = LockWait(lock=lock, wait_s=config.lock_wait_s, stopping=request.stopping)
    guard = PassGuard(wait=wait, deadline=deadline, budget=config.budget)
    try:
        with guard.hold():
            yield guard
    finally:
        # However the command ended, no deadline outlives it.
        deadline.close()
