"""The pass deadline and the bounded state lock (plan decision 8, and the seams a repair command drives).

The deadline is a budget of a pass's WORKING time: armed once the pass holds the lock, paused over
every lock wait, re-armed with what is left, and closed however the pass ends. Every test here
injects the timer factory or the exit function: no test starts a real timer that can reach
``os._exit``.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from filelock import FileLock

from soundtouch_watchdog.adapters.memory.serve import RecordingTimers, SteppedMonotonic
from soundtouch_watchdog.adapters.memory.site import FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.pass_guard import (
    DUMP_BOUND_S,
    EXIT_PAST_DEADLINE,
    DeadlineBudget,
    LockWait,
    PassDeadline,
    PassGuard,
    ProcessDeadline,
    SiteWaves,
    StateLock,
    daemon_timer,
    lock_wait_bound,
)
from soundtouch_watchdog.domain.errors import StateLockBusyError, StateLockTimeoutError, StateLockWaitStoppedError

if TYPE_CHECKING:
    from collections.abc import Generator
    from contextlib import AbstractContextManager
    from pathlib import Path

NOW = 1_790_519_120
#: How long a test waits for a thread it started; never the bound under test.
JOIN_S = 10.0
#: More attempts at a refusing lock than any bounded wait here makes (330 slices at most).
MOST_ATTEMPTS = 1000


def _deadline(
    timers: RecordingTimers, monotonic: ManualMonotonic, exits: list[int], *, budget_s: float = 300
) -> PassDeadline:
    return ProcessDeadline(timers=timers, exit_process=exits.append, monotonic=monotonic).budget(budget_s)


def _store(tmp_path: Path) -> FileStateStore:
    return FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(NOW), create=True)


def _hold_in_another_thread(store: FileStateStore, *, for_s: float) -> threading.Thread:
    """Hold the real state lock from another thread for ``for_s`` seconds; returns once it holds it."""
    held = threading.Event()

    def holder() -> None:
        other = FileLock(store.lock_path, fallback_to_soft=False)
        with other:
            held.set()
            threading.Event().wait(for_s)

    worker = threading.Thread(target=holder, daemon=True)
    worker.start()
    assert held.wait(JOIN_S), "the helper never took the lock"
    return worker


# --- the budget ---------------------------------------------------------------------------------


def test_a_deadline_runs_no_timer_until_the_pass_holds_the_lock() -> None:
    timers = RecordingTimers()
    exits: list[int] = []
    deadline = _deadline(timers, ManualMonotonic(), exits)
    assert timers.events == []
    deadline.resume()
    assert timers.events == ["timer start 300"]


def test_a_paused_deadline_resumes_with_the_working_time_left() -> None:
    timers, monotonic = RecordingTimers(), ManualMonotonic()
    exits: list[int] = []
    deadline = _deadline(timers, monotonic, exits)
    deadline.resume()
    monotonic.advance(100)
    deadline.pause()
    # A lock wait far longer than the whole budget costs the budget nothing.
    monotonic.advance(1000)
    deadline.resume()
    assert timers.events == ["timer start 300", "timer cancel", "timer start 200"]
    assert deadline.remaining_s == 200


def test_a_spent_budget_fires_as_soon_as_it_is_resumed() -> None:
    timers, monotonic = RecordingTimers(), ManualMonotonic()
    exits: list[int] = []
    deadline = _deadline(timers, monotonic, exits)
    deadline.resume()
    monotonic.advance(400)
    deadline.pause()
    deadline.resume()
    assert timers.events[-1] == "timer start 0"


def test_extending_a_running_deadline_rearms_it_with_the_longer_rest() -> None:
    timers, monotonic = RecordingTimers(), ManualMonotonic()
    exits: list[int] = []
    deadline = _deadline(timers, monotonic, exits)
    deadline.resume()
    monotonic.advance(10)
    deadline.extend(60)
    assert timers.events == ["timer start 300", "timer cancel", "timer start 350"]


def test_extending_a_paused_deadline_starts_nothing() -> None:
    timers, monotonic = RecordingTimers(), ManualMonotonic()
    exits: list[int] = []
    deadline = _deadline(timers, monotonic, exits)
    deadline.extend(60)
    assert timers.events == []
    deadline.resume()
    assert timers.events == ["timer start 360"]


def test_a_closed_deadline_is_cancelled_and_never_armed_again() -> None:
    timers = RecordingTimers()
    exits: list[int] = []
    deadline = _deadline(timers, ManualMonotonic(), exits)
    deadline.resume()
    deadline.close()
    deadline.resume()
    deadline.close()
    assert timers.events == ["timer start 300", "timer cancel"]
    assert timers.running == 0


def test_a_fired_timer_calls_the_exit_function_with_70() -> None:
    timers = RecordingTimers()
    exits: list[int] = []
    deadline = _deadline(timers, ManualMonotonic(), exits)
    deadline.resume()
    timers.fire_all()
    assert exits == [EXIT_PAST_DEADLINE] == [70]


def test_a_real_timer_past_its_budget_dumps_every_thread_then_exits_70(capfd: pytest.CaptureFixture[str]) -> None:
    # The production timer and dump, with the exit function injected: the one real timer a test
    # may start, since it cannot end the test process.
    exited = threading.Event()
    exits: list[int] = []

    def exit_process(code: int) -> None:
        exits.append(code)
        exited.set()

    deadline = ProcessDeadline(exit_process=exit_process).budget(0.05)
    deadline.resume()
    assert exited.wait(JOIN_S), "the deadline never fired"
    deadline.close()
    assert exits == [70]
    err = capfd.readouterr().err
    assert "past its deadline" in err
    assert "most recent call first" in err


def test_a_dump_that_blocks_does_not_keep_the_process_from_exiting() -> None:
    # A stalled journal fills the stderr pipe, or the hung thread holds the stream's writer lock:
    # the dump never returns, and the exit must not wait for it.
    release = threading.Event()
    exits: list[int] = []

    def blocked_dump() -> None:
        release.wait(JOIN_S * 3)

    process = ProcessDeadline(exit_process=exits.append, dump=blocked_dump, dump_bound_s=0.05)
    expiring = threading.Thread(target=process.expire, daemon=True)
    try:
        expiring.start()
        expiring.join(JOIN_S)
        assert not expiring.is_alive(), "the exit waited for a dump that never ends"
        assert exits == [70]
    finally:
        release.set()


def test_the_production_deadline_is_a_daemon_timer_and_os_exit() -> None:
    production = ProcessDeadline()
    assert production.timers is daemon_timer
    assert production.exit_process is os._exit
    assert production.dump_bound_s == DUMP_BOUND_S
    timer = daemon_timer(3600, lambda: None)
    # Built, never started: a daemon so a stopped serve never waits on it.
    assert timer.daemon


def test_the_lock_wait_bound_is_the_pass_deadline_plus_30_s() -> None:
    assert lock_wait_bound(300, margin_s=30) == 330


# --- the bounded lock ---------------------------------------------------------------------------


def _guard(
    store: FileStateStore, deadline_timers: RecordingTimers, *, wait_s: float, budget_s: float = 300
) -> tuple[PassGuard, list[int]]:
    exits: list[int] = []
    deadline = _deadline(deadline_timers, ManualMonotonic(), exits, budget_s=budget_s)
    budget = DeadlineBudget(base_s=budget_s, speaker_wave_s=60, stream_wave_s=15)
    return PassGuard(wait=LockWait(lock=store.lock, wait_s=wait_s), deadline=deadline, budget=budget), exits


def test_a_lock_held_past_the_bound_raises_busy_without_arming_the_deadline(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with store.lock():
        pass
    timers = RecordingTimers()
    guard, _ = _guard(store, timers, wait_s=0.2)
    holder = _hold_in_another_thread(store, for_s=2.0)
    with pytest.raises(StateLockBusyError) as busy, guard.hold():
        pytest.fail("the guard entered a lock another thread holds")
    holder.join(JOIN_S)
    assert busy.value.timeout_s == 0.2
    assert timers.events == []


def test_the_bound_holds_while_several_holders_are_queued(tmp_path: Path) -> None:
    # flock is not fair: a queue of holders can outlast any one holder's time. The bound is on
    # the wait, not on a holder, so the pass is skipped, never hung. Here one holder holds until
    # released and a second is provably queued behind it (its store said it is waiting).
    store = _store(tmp_path)
    with store.lock():
        pass
    release, first_holds = threading.Event(), threading.Event()
    second_queued, second_holds = threading.Event(), threading.Event()

    def first() -> None:
        with FileLock(store.lock_path, fallback_to_soft=False):
            first_holds.set()
            release.wait(JOIN_S * 3)

    def second() -> None:
        other = _store(tmp_path)
        with other.lock(timeout_s=JOIN_S * 3, on_wait=lambda _path: second_queued.set()):
            second_holds.set()

    guard, _ = _guard(store, RecordingTimers(), wait_s=0.2)
    refused: list[BaseException] = []

    def third_in_line() -> None:
        try:
            with guard.hold():
                pass
        except StateLockBusyError as exc:
            refused.append(exc)

    holders = [threading.Thread(target=first, daemon=True), threading.Thread(target=second, daemon=True)]
    waiter = threading.Thread(target=third_in_line, daemon=True)
    try:
        holders[0].start()
        assert first_holds.wait(JOIN_S), "the first holder never took the lock"
        holders[1].start()
        assert second_queued.wait(JOIN_S), "the second holder never queued"
        waiter.start()
        waiter.join(JOIN_S)
        assert not waiter.is_alive(), "the guard waited past its bound with two holders queued"
        assert len(refused) == 1
        # It gave up while the queue was still there: the second holder had not had the lock yet.
        assert not second_holds.is_set()
    finally:
        release.set()
    for holder in holders:
        holder.join(JOIN_S)
    assert second_holds.is_set()


def test_a_lock_wait_longer_than_the_deadline_never_fires_it(tmp_path: Path) -> None:
    # The deadline on a stepped clock, which fires a timer exactly when the clock passes its end:
    # the wait moves the clock three times past the whole budget, so a deadline running during
    # the wait would call the exit before the lock is had.
    store = _store(tmp_path)
    clock = SteppedMonotonic()
    exits: list[int] = []
    deadline = ProcessDeadline(timers=clock.timer, exit_process=exits.append, monotonic=clock).budget(300)

    @contextmanager
    def slow_lock(*, timeout_s: float | None) -> Generator[None]:
        clock.advance(1000)
        with store.lock(timeout_s=timeout_s):
            yield

    guard = PassGuard(wait=LockWait(lock=slow_lock, wait_s=JOIN_S), deadline=deadline, budget=None)
    with guard.hold():
        assert exits == []
    clock.advance(299)
    deadline.close()
    assert exits == []
    assert clock.events == ["timer start 300", "timer cancel"]


# --- a wait a stop can end ----------------------------------------------------------------------


def _refusing(store: FileStateStore, attempts: list[float | None]) -> StateLock:
    """A lock another process holds for ever: every attempt waits its whole timeout, then refuses."""

    @contextmanager
    def lock(*, timeout_s: float | None) -> Generator[None]:
        attempts.append(timeout_s)
        # Far more attempts than any wait here makes: a guard that never gives up fails, not spins.
        if len(attempts) > MOST_ATTEMPTS:
            raise AssertionError("the guard never gave up its wait")
        raise StateLockTimeoutError(store.lock_path, timeout_s=timeout_s or 0)
        yield  # a generator: the refusal comes on entering, as the real lock's does

    return lock


def test_a_guard_given_a_stop_gives_up_its_wait_between_two_slices(tmp_path: Path) -> None:
    store = _store(tmp_path)
    attempts: list[float | None] = []
    timers = RecordingTimers()
    # SIGTERM arrives during the second attempt.
    guard = PassGuard(
        wait=LockWait(lock=_refusing(store, attempts), wait_s=330, stopping=lambda: len(attempts) >= 2),
        deadline=_deadline(timers, ManualMonotonic(), []),
        budget=None,
    )
    with pytest.raises(StateLockWaitStoppedError), guard.hold():
        pytest.fail("the guard entered a lock it never had")
    assert attempts == [1.0, 1.0]
    assert timers.events == []


def test_a_guard_given_a_stop_still_gives_up_at_its_bound(tmp_path: Path) -> None:
    store = _store(tmp_path)
    attempts: list[float | None] = []
    deadline = _deadline(RecordingTimers(), ManualMonotonic(), [])
    guard = PassGuard(
        wait=LockWait(lock=_refusing(store, attempts), wait_s=2.5, stopping=lambda: False),
        deadline=deadline,
        budget=None,
    )
    with pytest.raises(StateLockBusyError) as busy, guard.hold():
        pytest.fail("the guard entered a lock it never had")
    assert attempts == [1.0, 1.0, 0.5]
    assert busy.value.timeout_s == 2.5


def test_every_wait_covers_the_scaled_deadline_of_the_site_the_guard_knows(tmp_path: Path) -> None:
    # A site read in 3 waves of speakers and 2 of streams: its longest holder (a pass, or an
    # accept) works up to 300 + 2 x 60 + 15 s, so a wait gives up only 30 s after that.
    store = _store(tmp_path)
    attempts: list[float | None] = []
    guard = PassGuard(
        wait=LockWait(
            lock=_refusing(store, attempts), wait_s=lock_wait_bound(300, margin_s=30), stopping=lambda: False
        ),
        deadline=_deadline(RecordingTimers(), ManualMonotonic(), []),
        budget=DeadlineBudget(base_s=300, speaker_wave_s=60, stream_wave_s=15),
        site=SiteWaves(speakers=3, streams=2),
    )
    with pytest.raises(StateLockBusyError) as busy, guard.hold():
        pytest.fail("the guard entered a lock it never had")
    assert busy.value.timeout_s == 465
    assert len(attempts) == 465


def test_a_guard_waits_longer_once_its_read_learned_the_site_takes_more_waves(tmp_path: Path) -> None:
    # The delivery re-lock of a pass that read a large site waits for as long as that site's
    # longest holder may work, not for a one-wave site's.
    store = _store(tmp_path)
    attempts: list[float | None] = []
    refusing = _refusing(store, attempts)
    calls: list[int] = []

    def lock(*, timeout_s: float | None) -> AbstractContextManager[None]:
        calls.append(1)
        return store.lock(timeout_s=timeout_s) if len(calls) == 1 else refusing(timeout_s=timeout_s)

    guard = PassGuard(
        wait=LockWait(lock=lock, wait_s=lock_wait_bound(300, margin_s=30), stopping=lambda: False),
        deadline=_deadline(RecordingTimers(), ManualMonotonic(), []),
        budget=DeadlineBudget(base_s=300, speaker_wave_s=60, stream_wave_s=15),
    )
    assert guard.site == SiteWaves(speakers=1, streams=1)
    with guard.hold():
        guard.speakers_planned(3)
    assert guard.site == SiteWaves(speakers=3, streams=1)
    with pytest.raises(StateLockBusyError) as busy, guard.hold():
        pytest.fail("the guard entered a lock it never had")
    assert busy.value.timeout_s == 450


def test_a_guard_without_a_stop_waits_in_one_piece(tmp_path: Path) -> None:
    # A command that says it is waiting (the lock's on_wait) must say it once, not once a slice.
    store = _store(tmp_path)
    attempts: list[float | None] = []
    deadline = _deadline(RecordingTimers(), ManualMonotonic(), [])
    guard = PassGuard(wait=LockWait(lock=_refusing(store, attempts), wait_s=330), deadline=deadline, budget=None)
    with pytest.raises(StateLockBusyError), guard.hold():
        pytest.fail("the guard entered a lock it never had")
    assert attempts == [330]


def test_holding_the_lock_arms_the_deadline_and_releasing_it_keeps_it_running(tmp_path: Path) -> None:
    store = _store(tmp_path)
    timers = RecordingTimers()
    guard, _ = _guard(store, timers, wait_s=1.0)
    with guard.hold():
        assert timers.events == ["timer start 300"]
    # Delivery runs after the release, under the same deadline.
    assert timers.running == 1


def test_a_plan_of_more_speaker_waves_than_one_extends_the_running_deadline(tmp_path: Path) -> None:
    store = _store(tmp_path)
    timers = RecordingTimers()
    guard, _ = _guard(store, timers, wait_s=1.0)
    with guard.hold():
        guard.speakers_planned(3)
        guard.streams_planned(1)
        guard.streams_planned(2)
    assert timers.events == [
        "timer start 300",
        "timer cancel",
        "timer start 420",
        "timer cancel",
        "timer start 435",
    ]


def test_working_outside_the_lock_arms_the_deadline_a_refused_wait_left_paused(tmp_path: Path) -> None:
    # A wait that gave up never re-armed the deadline; what the pass works next (a report, a
    # start message, a ping) is working time all the same, so it must run under the deadline.
    attempts: list[float | None] = []
    timers = RecordingTimers()
    deadline = _deadline(timers, ManualMonotonic(), [])
    guard = PassGuard(
        wait=LockWait(lock=_refusing(_store(tmp_path), attempts), wait_s=1.0), deadline=deadline, budget=None
    )
    with pytest.raises(StateLockBusyError), guard.hold():
        pytest.fail("the guard entered a lock it never had")
    assert timers.running == 0
    guard.working()
    assert timers.events == ["timer start 300"]
    guard.working()
    assert timers.events == ["timer start 300"], "a running deadline is not armed twice"


def test_working_after_the_deadline_closed_arms_nothing(tmp_path: Path) -> None:
    timers = RecordingTimers()
    deadline = _deadline(timers, ManualMonotonic(), [])
    guard = PassGuard(wait=LockWait(lock=_store(tmp_path).lock, wait_s=1.0), deadline=deadline, budget=None)
    deadline.close()
    guard.working()
    assert timers.events == []
