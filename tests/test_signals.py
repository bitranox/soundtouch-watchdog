"""The stop signal ``serve`` waits on: set by SIGTERM or SIGINT without a lock, and waking the wait."""

from __future__ import annotations

import signal
import threading
import time

import pytest

from soundtouch_watchdog.adapters.signals import STOP_SIGNALS, SignalStop, stopped_by_signals

#: How long a test waits for a thread it started; never the behaviour under test.
JOIN_S = 10.0
#: How soon "at once" must be; a stall of several seconds on a loaded runner still passes.
AT_ONCE_S = 5.0


def test_a_stop_from_another_thread_wakes_a_long_wait_at_once() -> None:
    with SignalStop() as stop:
        woke: list[bool] = []
        worker = threading.Thread(target=lambda: woke.append(stop.wait(600)), daemon=True)
        worker.start()
        threading.Event().wait(0.1)  # let the worker reach its select (had it not, it sees the flag)
        started = time.monotonic()
        stop.set()
        worker.join(JOIN_S)
        assert woke == [True]
        # The byte wakes the select at once; without it the wait would last its 600 s.
        assert time.monotonic() - started < AT_ONCE_S


def test_one_stop_wakes_everyone_who_waits_for_it() -> None:
    # serve's loop and the Wi-Fi sampler's thread wait on the same signal: whichever woke first must
    # not take the wake-up from the other, or serve sleeps on until its next pass is due.
    for _ in range(200):
        with SignalStop() as stop:
            ready = threading.Barrier(3)

            def wait(stop: SignalStop = stop, ready: threading.Barrier = ready) -> None:
                ready.wait()
                stop.wait(600)

            waiters = [threading.Thread(target=wait, daemon=True) for _ in range(2)]
            for waiter in waiters:
                waiter.start()
            ready.wait()
            time.sleep(0.002)
            stop.set()
            for waiter in waiters:
                waiter.join(JOIN_S)
            assert [waiter.is_alive() for waiter in waiters] == [False, False]


def test_a_wait_nobody_stops_ends_at_its_timeout_unset() -> None:
    with SignalStop() as stop:
        assert stop.wait(0.05) is False
        assert not stop.is_set()


def test_a_stopped_signal_answers_at_once_and_stays_set() -> None:
    with SignalStop() as stop:
        stop.set()
        stop.set()
        assert stop.wait(600) is True
        assert stop.wait(None) is True
        assert stop.is_set()


@pytest.mark.parametrize("signum", STOP_SIGNALS)
def test_sigterm_and_sigint_set_the_stop_and_the_old_handlers_come_back(signum: signal.Signals) -> None:
    before = signal.getsignal(signum)
    with SignalStop() as stop:
        with stopped_by_signals(stop):
            signal.raise_signal(signum)
            assert stop.is_set()
            assert stop.wait(600) is True
        assert signal.getsignal(signum) is before


def test_off_the_main_thread_no_handler_is_installed() -> None:
    before = {signum: signal.getsignal(signum) for signum in STOP_SIGNALS}
    seen: list[object] = []

    def elsewhere() -> None:
        with SignalStop() as stop, stopped_by_signals(stop):
            seen.extend(signal.getsignal(signum) for signum in STOP_SIGNALS)

    worker = threading.Thread(target=elsewhere, daemon=True)
    worker.start()
    worker.join(JOIN_S)
    assert seen == list(before.values())
