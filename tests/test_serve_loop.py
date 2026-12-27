"""The serve loop end to end: the M1 ``FakeSite``, a fake clock, spy notifiers and the real state file.

Every loop here runs on a :class:`FakeClock` that only its stop signal (or a double) moves, so a
day of passes runs in no time, and with the deadline's timer factory and exit function injected:
no test starts a timer that can reach ``os._exit``. The passes a loop ran are read back from their
one log line each (``pass_kind``, ``pass_at``).
"""

from __future__ import annotations

import ast
import errno
import inspect
import logging
import socket
import threading
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import lib_log_rich.runtime
import pytest
from filelock import FileLock
from lib_layered_config import Config
from message_levels import every_message
from pydantic import SecretStr

from soundtouch_watchdog.adapters.config.watchdog import (
    AccountRepairSettings,
    AlertSettings,
    ClockRepairSettings,
    HeartbeatSettings,
    Intervals,
    MessagesSettings,
    NtfySettings,
    RepairSettings,
    StateSettings,
    Thresholds,
    Timeouts,
    WatchdogSettings,
    repair_warnings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.email import EmailConfig
from soundtouch_watchdog.adapters.heartbeat import HttpHeartbeat
from soundtouch_watchdog.adapters.logging.setup import init_logging
from soundtouch_watchdog.adapters.memory.serve import (
    ClockedRunWithin,
    ClockedStop,
    RecordingTimers,
    ServeDoubles,
    SimulatedKill,
    SpyHeartbeat,
    SpyNotifier,
    SteppedMonotonic,
)
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, FakeStream, ManualMonotonic
from soundtouch_watchdog.adapters.notifiers import EmailNotifier, NtfyNotifier
from soundtouch_watchdog.adapters.notifiers.email import SendTiming
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application import serve as serve_module
from soundtouch_watchdog.application.pass_guard import LockWait, PassGuard, ProcessDeadline
from soundtouch_watchdog.application.serve import (
    DELIVERY_NOT_RECORDED,
    DELIVERY_NOT_RECORDED_ON_STOP,
    ServeLoop,
    ServePorts,
    ServeSeams,
)
from soundtouch_watchdog.application.state import CorruptNotice, FailingPasses
from soundtouch_watchdog.application.watch_pass import PassKind, PassPorts, run_pass
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, LatchReason, RepairLatch
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.errors import StartMessageUndeliveredError, StateLockBusyError, StateLockTimeoutError
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.floor import MessageFloor
from soundtouch_watchdog.domain.notify import NotifierHealth, NotifierStreak, SendOutcome
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.spoken import Language
from soundtouch_watchdog.domain.watch import AlertKey
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator
    from contextlib import AbstractContextManager
    from typing import IO

    from btx_lib_mail.lib_mail import DeliveryOptions
    from pytest_httpserver import HTTPServer

    from soundtouch_watchdog.application.ports import Heartbeat, Notifier, StateStore
    from soundtouch_watchdog.application.site import SiteAccess
    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.digest import Message

NOW = 1_790_519_120
SITE_S = 600
ONE = "F0F000000003"
TWO = "F0F00000000D"
PASS_LOGGER = "soundtouch_watchdog.application.watch_pass"
LOOP_LOGGER = "soundtouch_watchdog.application.serve"
#: How long a test waits for a thread it started; never a bound under test.
JOIN_S = 10.0


#: The loop's own schedule is what most tests watch; the start message has tests of its own.
_NO_START = every_message({"email": {"start": False}, "ntfy": {"start": False}})


def _settings(
    tmp_path: Path,
    *,
    hold_s: int = 0,
    station_pass_s: int = 86_400,
    service_down: int = 3,
    max_parallel: int = 8,
    messages: MessagesSettings | None = None,
    floor_s: int | None = 0,
) -> WatchdogSettings:
    # Most tests watch what one pass sends, pass after pass, so the hourly floor is off for them;
    # None keeps the shipped default, for the tests of the floor itself.
    alerts = AlertSettings(site="home", confirm_hold_s=hold_s)
    if floor_s is not None:
        alerts = alerts.model_copy(update={"min_interval_s": floor_s})
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        # The fixtures' clocks are one captured instant, and these loops span days.
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=SITE_S, station_pass_s=station_pass_s, pass_deadline_s=300),
        thresholds=Thresholds(service_down=service_down),
        timeouts=Timeouts(max_parallel=max_parallel),
        alerts=alerts,
        messages=_NO_START if messages is None else messages,
        state=StateSettings(directory=str(tmp_path / "state")),
    )


def _healthy_streams(site: FakeSite, settings: WatchdogSettings) -> int:
    """Answer every preset's stream as a playing station; the number of distinct streams."""
    opener = site_opener(transport=site.transport(), clock=FakeClock(NOW))
    with opener(settings) as access:
        streams = {
            preset.stream
            for device in access.service.devices().devices
            for preset in access.speakers.read(device).presets
            if preset.stream
        }
    for stream in streams:
        site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    site.requests.clear()
    return len(streams)


@dataclass
class Rig:
    """One serve loop's world: the site, the settings, the clock, the state file and the deadline seams."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore
    timers: RecordingTimers
    exits: list[int]
    monotonic: ManualMonotonic

    def loop(
        self,
        *notifiers: Notifier,
        lock: Callable[..., AbstractContextManager[None]] | None = None,
        lock_wait_s: float | None = None,
        open_site: Callable[[], AbstractContextManager[SiteAccess]] | None = None,
        deadline: ProcessDeadline | None = None,
        heartbeat: Heartbeat | None = None,
        store: StateStore | None = None,
        holds: bool = False,
    ) -> ServeLoop:
        # ``holds``: the seconds that end a confirm hold pass with the wall clock's.
        config = serve_config(self.settings, notifiers=[n.name for n in notifiers])
        if lock_wait_s is not None:
            config = replace(config, lock_wait_s=lock_wait_s)
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = ServePorts(
            open_site=open_site if open_site is not None else lambda: opener(self.settings),
            store=store if store is not None else self.store,
            notifiers=notifiers,
            clock=self.clock,
            heartbeat=heartbeat,
        )
        if deadline is None:
            monotonic = self.clock.monotonic if holds else self.monotonic
            deadline = ProcessDeadline(timers=self.timers, exit_process=self.exits.append, monotonic=monotonic)
        return ServeLoop(ports, config, seams=ServeSeams(lock=lock, deadline=deadline))

    def state(self) -> StoredState:
        with self.store.lock():
            return self.store.load()

    def save(self, change: Callable[[StoredState], StoredState]) -> None:
        with self.store.lock():
            self.store.save(change(self.store.load()))


def _rig(
    site: FakeSite,
    tmp_path: Path,
    *,
    messages: MessagesSettings | None = None,
    floor_s: int | None = 0,
    **settings: int,
) -> Rig:
    chosen = _settings(tmp_path, messages=messages, floor_s=floor_s, **settings)
    _healthy_streams(site, chosen)
    clock = FakeClock(NOW)
    return Rig(
        site=site,
        settings=chosen,
        clock=clock,
        store=FileStateStore(state_file(chosen.state), clock=clock, create=True),
        timers=RecordingTimers(),
        exits=[],
        monotonic=ManualMonotonic(),
    )


def _passes(caplog: pytest.LogCaptureFixture) -> list[tuple[str, int]]:
    return [
        (record.__dict__["pass_kind"], record.__dict__["pass_at"] - NOW)
        for record in caplog.records
        if record.name == PASS_LOGGER
    ]


def _failures(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == LOOP_LOGGER and record.levelno == logging.ERROR]


@pytest.fixture(autouse=True)
def _log_every_pass(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    with caplog.at_level(logging.INFO):
        yield


def _held_elsewhere(store: FileStateStore) -> tuple[threading.Event, Callable[[], None]]:
    """A helper thread that takes the real lock when started and holds it until released."""
    release, held = threading.Event(), threading.Event()

    def holder() -> None:
        with FileLock(store.lock_path, fallback_to_soft=False):
            held.set()
            release.wait(JOIN_S * 3)

    def start() -> None:
        threading.Thread(target=holder, daemon=True).start()
        assert held.wait(JOIN_S), "the helper never took the lock"

    return release, start


def _run_in_thread(loop: ServeLoop, stop: ClockedStop) -> threading.Thread:
    """Run the loop where a hang cannot hang the test: the test joins with its own timeout."""
    worker = threading.Thread(target=loop.run, args=(stop,), daemon=True)
    worker.start()
    worker.join(JOIN_S)
    return worker


# --- the schedule -------------------------------------------------------------------------------


def test_the_first_pass_probes_the_stations_and_a_site_pass_follows_every_interval(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    stop = ClockedStop(rig.clock, waits=2)
    rig.loop(SpyNotifier("ntfy")).run(stop)
    assert _passes(caplog) == [("station", 0), ("site", 600), ("site", 1200)]
    assert stop.waited == [600, 600, 600]
    assert rig.exits == []


def test_a_due_station_pass_replaces_the_site_pass_of_its_tick(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, station_pass_s=1800)
    rig.loop(SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=4))
    assert _passes(caplog) == [("station", 0), ("site", 600), ("site", 1200), ("station", 1800), ("site", 2400)]


def test_a_pass_that_overran_its_interval_is_followed_by_one_pass_not_a_burst(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    # The first delivery takes 2000 s: three site slots pass while it runs.
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: rig.clock.advance(2000) if len(ntfy.sent) == 1 else None)
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=1))
    assert _passes(caplog) == [("station", 0), ("site", 2000), ("site", 2600)]


def test_a_clock_set_back_keeps_the_next_pass_one_interval_away(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: rig.clock.advance(-86_400))
    stop = ClockedStop(rig.clock, waits=0)
    rig.loop(ntfy).run(stop)
    assert stop.waited == [600]


def test_a_held_alert_is_rechecked_once_its_hold_ends(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, hold_s=300)
    home_site.service_up = False
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy, holds=True).run(ClockedStop(rig.clock, waits=4))
    # service-down reaches its threshold of 3 at 1200, is held for 300 s, and confirmed at 1500.
    assert _passes(caplog) == [("station", 0), ("site", 600), ("site", 1200), ("recheck", 1500), ("site", 1800)]
    assert [message.urgent for message in ntfy.sent] == [True]
    assert "service-down" in ntfy.sent[0].body
    key = rig.state().watch.keys[AlertKey(FindingKind.SERVICE_DOWN, "service")]
    assert key.last_alert_at == NOW + 1500


def test_a_held_notifier_failing_key_is_rechecked_too(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, hold_s=300)
    failed = {"email": SendOutcome.failed("refused")}
    names = ("email", "ntfy")
    twice = NotifierHealth.empty().after(failed, configured=names).after(failed, configured=names)
    rig.save(lambda s: replace(s, notifier_health=twice))
    email, ntfy = SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, holds=True).run(ClockedStop(rig.clock, waits=3))
    # The first pass's delivery is email's third failure; the next pass holds notifier-failing,
    # and the recheck at the end of its hold sends it through the notifier that works.
    assert _passes(caplog) == [("station", 0), ("site", 600), ("recheck", 900), ("site", 1200)]
    alert = ntfy.sent[-1]
    assert alert.urgent
    assert "notifier-failing" in alert.body
    assert "email notifier" in alert.body


def test_a_failed_recheck_keeps_the_site_cadence(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, hold_s=300)
    home_site.service_up = False
    opener = site_opener(transport=home_site.transport(), clock=rig.clock)
    opened: list[int] = []

    def open_site() -> AbstractContextManager[SiteAccess]:
        opened.append(rig.clock.now() - NOW)
        if opened[-1] == 1500:
            raise RuntimeError("the recheck could not open the site")
        return opener(rig.settings)

    rig.loop(SpyNotifier("ntfy"), open_site=open_site, holds=True).run(ClockedStop(rig.clock, waits=4))
    assert opened == [0, 600, 1200, 1500, 1800]
    assert [r.__dict__["pass_kind"] for r in _failures(caplog)] == ["recheck"]
    assert _passes(caplog) == [("station", 0), ("site", 600), ("site", 1200), ("site", 1800)]


# --- recording a delivery -----------------------------------------------------------------------


def test_a_delivery_record_keeps_what_accept_changed_between_the_pass_and_the_record(
    home_site: FakeSite, tmp_path: Path
) -> None:
    home_site.speakers["192.0.2.12"].reachable = False
    rig = _rig(home_site, tmp_path)
    unreachable = AlertKey(FindingKind.UNREACHABLE, TWO)

    def accept(_message: Message) -> None:
        # What `accept` does meanwhile: retire a last-known-good and a key, under the lock.
        def retire(state: StoredState) -> StoredState:
            assert unreachable in state.watch.keys
            watch = replace(
                state.watch,
                baselines={k: v for k, v in state.watch.baselines.items() if k != ONE},
                keys={k: v for k, v in state.watch.keys.items() if k != unreachable},
            )
            return replace(state, watch=watch)

        rig.save(retire)

    rig.loop(SpyNotifier("ntfy", on_send=accept)).run(ClockedStop(rig.clock, waits=0))
    state = rig.state()
    assert ONE not in state.watch.baselines
    assert unreachable not in state.watch.keys
    assert not state.first_pass_summary.due


def test_a_delivered_alert_is_recorded_at_the_clock_after_its_delivery(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1)
    home_site.service_up = False
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: rig.clock.advance(5))
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    key = rig.state().watch.keys[AlertKey(FindingKind.SERVICE_DOWN, "service")]
    assert (key.alerted, key.last_alert_at) == (True, NOW + 5)


def test_the_first_pass_summary_is_settled_only_once_it_was_delivered(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    answers = iter(["refused", None])
    ntfy = SpyNotifier("ntfy")
    ntfy.on_send = lambda _m: setattr(ntfy, "fails_with", next(answers))
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=2))
    first, second = ntfy.sent[:2]
    assert first == second
    assert "Last-known-good taken so far:" in first.body
    assert len(ntfy.sent) == 2
    delivered = [r.__dict__["pass_delivered"] for r in caplog.records if r.name == PASS_LOGGER]
    assert delivered == [False, True, None]
    state = rig.state()
    assert state.first_pass_summary.delivered
    assert state.notifier_health == NotifierHealth.empty()


def test_a_notifier_no_longer_configured_loses_its_health_at_start(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    rig.save(lambda s: replace(s, notifier_health=NotifierHealth({"pager": NotifierStreak(3, "refused")})))
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert "notifier-failing" not in ntfy.sent[0].body
    assert not ntfy.sent[0].urgent
    assert rig.state().notifier_health == NotifierHealth.empty()


# --- stopping -----------------------------------------------------------------------------------


class _WatchedStop:
    """A real event whose wait says when the loop entered it."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.waiting = threading.Event()

    def is_set(self) -> bool:
        return self.event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        self.waiting.set()
        return self.event.wait(timeout)


def test_a_stop_during_the_wait_returns_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    stop = _WatchedStop()
    worker = threading.Thread(target=rig.loop(SpyNotifier("ntfy")).run, args=(stop,), daemon=True)
    worker.start()
    assert stop.waiting.wait(JOIN_S), "the loop never waited"
    stop.event.set()
    # The loop waits 600 s on the fake clock's schedule; only the stop can end it this soon.
    worker.join(JOIN_S)
    assert not worker.is_alive()
    with FileLock(rig.store.lock_path, fallback_to_soft=False).acquire(timeout=0):
        pass


def test_a_stop_during_a_pass_finishes_it_records_it_and_lets_go_of_the_lock(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    stop = ClockedStop(rig.clock, waits=100)
    held: list[bool] = []

    @contextmanager
    def lock_then_stop(*, timeout_s: float | None) -> Generator[None]:
        with rig.store.lock(timeout_s=timeout_s):
            held.append(True)
            if len(held) == 2:
                stop.set()  # SIGTERM while the pass holds the lock
            yield

    rig.loop(SpyNotifier("ntfy"), lock=lock_then_stop).run(stop)
    assert _passes(caplog) == [("station", 0)]
    assert stop.waited == []
    assert rig.state().first_pass_summary.delivered
    with FileLock(rig.store.lock_path, fallback_to_soft=False).acquire(timeout=0):
        pass


# --- failing passes -----------------------------------------------------------------------------


def test_a_failing_pass_is_counted_in_the_state_and_a_completed_pass_resets_it(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    opener = site_opener(transport=home_site.transport(), clock=rig.clock)
    broken = [True, True]

    def open_site() -> AbstractContextManager[SiteAccess]:
        if broken and broken.pop():
            raise RuntimeError("the site could not be opened")
        return opener(rig.settings)

    loop = rig.loop(SpyNotifier("ntfy"), open_site=open_site)
    loop.run(ClockedStop(rig.clock, waits=1))
    assert [r.__dict__["pass_failing_consecutive"] for r in _failures(caplog)] == [1, 2]
    assert all(r.__dict__["pass_failing_persisted"] for r in _failures(caplog))
    assert "RuntimeError: the site could not be opened" in _failures(caplog)[0].getMessage()
    assert rig.state().failing_passes == FailingPasses(consecutive=2, since=NOW)
    assert loop.failing_passes.consecutive == 2
    # A failed station pass is still owed: the next tick is a station pass, and it completes.
    loop.run(ClockedStop(rig.clock, waits=1))
    assert _passes(caplog) == [("station", 1200)]
    assert rig.state().failing_passes == FailingPasses()
    assert loop.failing_passes.consecutive == 0


def test_a_pass_failing_inside_the_load_is_counted_in_memory(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    # A directory where the state file should be: every load fails, so nothing can be written.
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.mkdir()
    opener = site_opener(transport=home_site.transport(), clock=rig.clock)
    counts: list[int] = []
    opened: list[int] = []

    def open_site() -> AbstractContextManager[SiteAccess]:
        counts.append(loop.failing_passes.consecutive)
        opened.append(len(opened))
        if len(opened) == 4:
            rig.store.path.rmdir()  # the fourth pass finds the state readable again
        return opener(rig.settings)

    loop = rig.loop(SpyNotifier("ntfy"), open_site=open_site)
    loop.run(ClockedStop(rig.clock, waits=3))
    failures = _failures(caplog)
    assert [r.__dict__["pass_failing_consecutive"] for r in failures] == [1, 2, 3]
    assert not any(r.__dict__["pass_failing_persisted"] for r in failures)
    # Counted in memory while nothing could be written, and reset by the pass that completed.
    assert counts == [0, 1, 2, 3]
    assert loop.failing_passes.consecutive == 0
    assert _passes(caplog) == [("station", 1800)]
    assert rig.state().failing_passes.consecutive == 0


class _BadStrError(Exception):
    """An exception whose own text can never be read, raised as the top of a failing pass's chain."""

    def __str__(self) -> str:
        raise ValueError("broken __str__")


def test_a_broken_str_as_the_top_exception_does_not_stop_serve(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # An exception whose __str__ raises, raised as the TOP of a failing pass's chain (not only
    # as a cause further down it), must not end serve, must not stop the remaining notifiers,
    # and the failing-pass report at the threshold must still be sent.
    rig = _rig(home_site, tmp_path)

    def open_site() -> AbstractContextManager[SiteAccess]:
        raise _BadStrError()

    ntfy = SpyNotifier("ntfy")
    loop = rig.loop(ntfy, open_site=open_site)
    loop.run(ClockedStop(rig.clock, waits=3))
    failures = _failures(caplog)
    assert [r.__dict__["pass_failing_consecutive"] for r in failures] == [1, 2, 3, 4]
    assert loop.failing_passes.consecutive == 4
    assert "_BadStrError: <exception str() failed>" in failures[0].getMessage()
    assert any("3 passes failed in a row" in message.subject for message in ntfy.sent)


# --- the lock and the deadline (the seams M3 drives) --------------------------------------------


def test_serve_skips_a_pass_when_the_lock_is_held_past_its_bound(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    with rig.store.lock():
        pass
    release, hold = _held_elsewhere(rig.store)
    hold()
    try:
        loop = rig.loop(SpyNotifier("ntfy"), lock_wait_s=0.2)
        worker = _run_in_thread(loop, ClockedStop(rig.clock, waits=1))
        hung = worker.is_alive()
    finally:
        release.set()
    assert not hung, "serve waited for the lock past its bound"
    failures = _failures(caplog)
    assert [r.__dict__["pass_failing_consecutive"] for r in failures] == [1, 2]
    assert "StateLockBusyError" in failures[0].__dict__["pass_error"]
    assert home_site.requests == []
    assert rig.exits == []
    assert loop.failing_passes.consecutive == 2


class _BusyFromTheFirstWait:
    """The loop's stop signal; from the first wait between passes on, ``busy[0]`` is set."""

    def __init__(self, stop: ClockedStop, busy: list[bool]) -> None:
        self._stop = stop
        self._busy = busy

    def is_set(self) -> bool:
        return self._stop.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        self._busy[0] = True
        return self._stop.wait(timeout)


def test_after_a_pass_a_lock_wait_covers_the_scaled_deadline_of_the_site_it_read(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Read one address at a time, the two speakers take 2 waves and the streams one wave each: an
    # accept (or any holder bounded the same way) on this site may work 300 + 60 + (n-1) x 15 s,
    # so the next pass waits 30 s past that before it gives up, never the one-wave 330 s.
    rig = _rig(home_site, tmp_path, max_parallel=1)
    streams = len(home_site.streams)
    busy = [False]
    rig.loop(SpyNotifier("ntfy"), lock=_busy_lock(rig, busy)).run(
        _BusyFromTheFirstWait(ClockedStop(rig.clock, waits=1), busy)
    )
    failures = _failures(caplog)
    assert failures
    bound = 300 + 30 + 60 + (streams - 1) * 15
    assert f"stayed held past {bound:g} s" in failures[0].__dict__["pass_error"]


def _held_after_the_start(rig: Rig) -> Callable[..., AbstractContextManager[None]]:
    """The real lock for the start's read, then refused: an ``accept`` took it right after the start."""
    calls: list[float | None] = []

    @contextmanager
    def lock(*, timeout_s: float | None) -> Generator[None]:
        calls.append(timeout_s)
        if len(calls) > 1:
            raise StateLockTimeoutError(rig.store.lock_path, timeout_s=timeout_s or 0)
        with rig.store.lock(timeout_s=timeout_s):
            yield

    return lock


def test_after_a_start_the_first_lock_wait_covers_the_scaled_deadline_of_the_speakers_the_state_holds(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A restart knows the site only from the state it reads at start: two speakers read one
    # address at a time take 2 waves, so an accept holding the lock right after the start may
    # work 300 + 60 s, and the first pass waits 30 s past that, never the one-wave 330 s. Accept
    # probes no streams, so the stream waves stay unknown until a station pass plans them.
    rig = _rig(home_site, tmp_path, max_parallel=1)
    rig.loop(SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    assert len(rig.state().watch.baselines) == 2
    caplog.clear()

    restarted = rig.loop(SpyNotifier("ntfy"), lock=_held_after_the_start(rig))
    restarted.run(ClockedStop(rig.clock, waits=0))
    (failure,) = _failures(caplog)
    assert "StateLockBusyError" in failure.__dict__["pass_error"]
    assert f"stayed held past {300 + 30 + 60:g} s" in failure.__dict__["pass_error"]


def test_a_pass_with_the_lock_held_past_its_bound_raises_busy_having_read_nothing(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path)
    with rig.store.lock():
        pass
    deadline = ProcessDeadline(timers=rig.timers, exit_process=rig.exits.append).budget(300)
    guard = PassGuard(wait=LockWait(lock=rig.store.lock, wait_s=0.2), deadline=deadline, budget=None)
    release, hold = _held_elsewhere(rig.store)
    hold()
    try:
        opener = site_opener(transport=home_site.transport(), clock=rig.clock)
        with opener(rig.settings) as access, pytest.raises(StateLockBusyError):
            run_pass(
                access,
                rig.store,
                kind=PassKind.SITE,
                config=serve_config(rig.settings, notifiers=("email", "ntfy")).passes,
                ports=PassPorts(guard=guard),
            )
    finally:
        release.set()
    assert home_site.requests == []
    assert rig.timers.events == []


def test_a_lock_held_across_the_delivery_re_lock_skips_the_record_not_the_pass(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Every speaker and every stream in one wave, so the re-lock's bound stays the 0.2 s given.
    rig = _rig(home_site, tmp_path, max_parallel=16)
    release, hold = _held_elsewhere(rig.store)
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: hold())
    loop = rig.loop(ntfy, lock_wait_s=0.2)
    try:
        worker = _run_in_thread(loop, ClockedStop(rig.clock, waits=0))
        hung = worker.is_alive()
    finally:
        release.set()
    assert not hung, "the delivery re-lock waited past its bound"
    assert _failures(caplog) == []
    assert rig.exits == []
    (line,) = [r for r in caplog.records if r.name == PASS_LOGGER]
    assert line.levelno == logging.WARNING
    assert DELIVERY_NOT_RECORDED in line.getMessage()
    assert line.__dict__["pass_delivery_recorded"] is False
    assert rig.state().first_pass_summary.due
    # Once the holder let go, the next pass sends the same message again: a duplicate, not a loss.
    ntfy.on_send = None
    loop.run(ClockedStop(rig.clock, waits=1))
    assert len(ntfy.sent) == 2
    assert ntfy.sent[0] == ntfy.sent[1]
    assert rig.state().first_pass_summary.delivered


def test_no_deadline_runs_during_either_lock_wait_of_a_pass(home_site: FakeSite, tmp_path: Path) -> None:
    # Every speaker and every stream in one wave: the deadline keeps its base budget.
    rig = _rig(home_site, tmp_path, max_parallel=16)
    events = rig.timers.events

    @contextmanager
    def logged_lock(*, timeout_s: float | None) -> Generator[None]:
        events.append("lock wait")
        rig.monotonic.advance(1000)  # a wait longer than the whole deadline
        with rig.store.lock(timeout_s=timeout_s):
            events.append("lock held")
            yield
            rig.monotonic.advance(10)  # working time under the lock
        events.append("lock released")

    rig.loop(SpyNotifier("ntfy"), lock=logged_lock).run(ClockedStop(rig.clock, waits=0))
    start = ["lock wait", "lock held", "timer start 300", "lock released", "timer cancel"]
    the_pass = ["lock wait", "lock held", "timer start 300", "lock released"]
    the_record = ["timer cancel", "lock wait", "lock held", "timer start 290", "lock released", "timer cancel"]
    assert events == start + the_pass + the_record
    assert rig.exits == []


@pytest.mark.parametrize("ending", ["completes", "raises", "is killed"])
def test_no_deadline_outlives_the_pass(home_site: FakeSite, tmp_path: Path, ending: str) -> None:
    rig = _rig(home_site, tmp_path)

    def on_send(_message: Message) -> None:
        if ending == "raises":
            raise RuntimeError("the notifier broke")
        if ending == "is killed":
            raise SimulatedKill

    loop = rig.loop(SpyNotifier("ntfy", on_send=on_send))
    if ending == "is killed":
        with pytest.raises(SimulatedKill):
            loop.run(ClockedStop(rig.clock, waits=0))
    else:
        loop.run(ClockedStop(rig.clock, waits=0))
    assert rig.timers.events.count("timer start 300") >= 2
    assert rig.timers.running == 0
    assert rig.exits == []


def test_the_pass_deadline_grows_with_the_waves_of_speakers_and_streams(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, max_parallel=1)
    streams = _healthy_streams(home_site, rig.settings)
    rig.loop(SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    pass_events = rig.timers.events[2:7]
    # Two speakers one at a time: one more wave of a speaker read and its stored presets
    # (30 + 30 s); ten streams one at a time: nine more waves of a stream probe (15 s each).
    assert pass_events == [
        "timer start 300",
        "timer cancel",
        "timer start 360",
        "timer cancel",
        f"timer start {360 + (streams - 1) * 15}",
    ]


# --- composition --------------------------------------------------------------------------------


def test_the_composition_root_derives_the_lock_bound_and_uses_serves_store(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    config = serve_config(settings, notifiers=("email", "ntfy"))
    assert config.lock_wait_s == settings.intervals.pass_deadline_s + settings.intervals.lock_wait_margin_s
    ntfy = SpyNotifier("ntfy")
    loop = build_testing(site=home_site, now=NOW).serve_loop(settings, notifiers=(ntfy,))
    stop = ClockedStop(FakeClock(NOW), waits=0)
    ntfy.on_send = lambda _m: stop.set()
    loop.run(stop)
    assert state_file(settings.state).is_file()
    assert len(ntfy.sent) == 1


# --- a delivery inside the pass deadline --------------------------------------------------------

#: A relay that answers every SMTP command after this long: just inside smtplib's 30 s step timeout.
RELAY_ANSWER_S = 25.0
#: The commands one mail takes: greeting, EHLO, STARTTLS, EHLO, AUTH, MAIL FROM, RCPT TO, DATA.
SMTP_COMMANDS = 8


class TarpitRelay:
    """A btx_lib_mail Transport for a relay that answers each command after ``RELAY_ANSWER_S``.

    Every answer moves the stepped clock, so the pass deadline fires where a real one would. A
    step longer than the attempt's socket timeout ends in smtplib's timeout, as on the wire.
    """

    def __init__(self, clock: SteppedMonotonic) -> None:
        self._clock = clock
        self.timeouts: list[float] = []

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        self.timeouts.append(delivery.timeout)
        for _command in range(SMTP_COMMANDS):
            if delivery.timeout < RELAY_ANSWER_S:
                self._clock.advance(delivery.timeout)
                raise TimeoutError("timed out")
            self._clock.advance(RELAY_ANSWER_S)


def _email_to(recipients: int) -> EmailConfig:
    return EmailConfig(
        smtphosts=["smtp.example.com:587"],
        from_address="watchdog@example.com",
        recipients=[f"owner{number}@example.com" for number in range(recipients)],
    )


@pytest.mark.parametrize(
    ("read_s", "recipients"),
    [(120, 1), (290, 2)],
    ids=["a-120-s-read-and-one-recipient", "a-290-s-read-and-two-recipients"],
)
def test_a_slow_relay_cannot_end_the_pass_before_ntfy_was_tried(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, read_s: float, recipients: int
) -> None:
    # Review I1 at the default settings (email first, ntfy second): a relay answering every
    # command in 25 s holds one mail for 8 x 25 = 200 s. The fixture's ten streams take two waves,
    # so the deadline is 300 + 15 = 315 s. The first case is the review's (its 100 s read becomes
    # 120 s to overrun the 315 s the same way); the second needs both halves of the fix (the
    # email's own 60 s bound, and the deadline grown by the notifiers' budgets): without either,
    # the deadline fires inside the email send and ntfy is never tried.
    rig = _rig(home_site, tmp_path)
    settings = rig.settings.model_copy(update={"ntfy": NtfySettings(topic="watchdog-home")})
    clock = SteppedMonotonic()
    events = clock.events

    def published(_request: httpx2.Request) -> httpx2.Response:
        events.append("ntfy published")
        return httpx2.Response(200, json={"id": "x1"})

    relay = TarpitRelay(clock)
    email = EmailNotifier(
        _email_to(recipients),
        budget_s=settings.timeouts.email_budget_s,
        transport=relay,
        timing=SendTiming(run_within=ClockedRunWithin(clock), monotonic=clock),
    )
    ntfy = NtfyNotifier(settings.ntfy, transport=lambda: httpx2.MockTransport(published))
    deadline = ProcessDeadline(
        timers=clock.timer, exit_process=lambda code: events.append(f"exit {code}"), monotonic=clock, dump=lambda: None
    )
    holds: list[float | None] = []

    @contextmanager
    def read_under_the_lock(*, timeout_s: float | None) -> Generator[None]:
        with rig.store.lock(timeout_s=timeout_s):
            holds.append(timeout_s)
            yield
            if len(holds) == 2:
                clock.advance(read_s)  # the pass reads the site while it holds the lock

    rig.loop(email, ntfy, lock=read_under_the_lock, deadline=deadline).run(ClockedStop(rig.clock, waits=0))
    assert [event for event in events if not event.startswith("timer")] == ["ntfy published"]
    # The email was tried and given up at its budget, not at the relay's pace.
    assert clock() == read_s + settings.timeouts.email_budget_s
    assert relay.timeouts == [30.0]
    (line,) = [r for r in caplog.records if r.name == PASS_LOGGER]
    assert line.levelno == logging.INFO
    assert (line.__dict__["pass_delivered"], line.__dict__["pass_delivery_recorded"]) == (True, True)
    assert _failures(caplog) == []
    state = rig.state()
    assert state.first_pass_summary.delivered
    assert state.notifier_health.streaks["email"] == NotifierStreak(
        1, "no SMTP host took the mail within its budget of 60 s"
    )


def test_the_deadline_grows_by_the_notifiers_budgets_only_before_a_message_is_sent(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Every speaker and every stream in one wave: the deadline keeps its base budget.
    rig = _rig(home_site, tmp_path, max_parallel=16)
    email, ntfy = SpyNotifier("email", budget_s=60), SpyNotifier("ntfy", budget_s=10)
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=1))
    start = ["timer start 300", "timer cancel"]
    # The first pass sends the first-pass summary: 300 + 60 + 10 before it, the record after.
    summary = ["timer start 300", "timer cancel", "timer start 370", "timer cancel", "timer start 370", "timer cancel"]
    # The second pass has nothing to send: nothing to extend, nothing to record.
    quiet = ["timer start 300", "timer cancel"]
    assert rig.timers.events == start + summary + quiet
    assert (len(email.sent), len(ntfy.sent)) == (1, 1)


# --- a stop inside a lock wait ------------------------------------------------------------------


def test_a_stop_during_the_first_lock_wait_ends_the_loop_within_a_slice(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    stop = ClockedStop(rig.clock, waits=100)
    attempts: list[float | None] = []

    @contextmanager
    def held_elsewhere_then_stopped(*, timeout_s: float | None) -> Generator[None]:
        attempts.append(timeout_s)
        if len(attempts) == 1:
            with rig.store.lock(timeout_s=timeout_s):  # the start finds the lock free
                yield
            return
        if len(attempts) == 3:
            stop.set()  # SIGTERM while the first pass waits for a lock another command holds
        raise StateLockTimeoutError(rig.store.lock_path, timeout_s=timeout_s or 0)

    rig.loop(SpyNotifier("ntfy"), lock=held_elsewhere_then_stopped).run(stop)
    # One slice after the stop, not the whole 330 s bound; nothing read, nothing counted.
    assert attempts == [1.0, 1.0, 1.0]
    assert home_site.requests == []
    assert _passes(caplog) == []
    assert _failures(caplog) == []
    assert stop.waited == []


def test_serve_started_names_each_repair_kind_live_or_dry(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A master dry_run = false does not make the account repair live: the start line's own text
    # says which kind runs live and which dry, so the owner sees it without reading the config.
    # The console and dump formats show the message only, never a structured extra.
    rig = _rig(home_site, tmp_path)
    repair = rig.settings.repair.model_copy(
        update={
            "enabled": True,
            "dry_run": False,
            "kinds": (FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET),
            "account": AccountRepairSettings(dry_run=False),
            "clock": ClockRepairSettings(dry_run=True),
        }
    )
    rig.settings = rig.settings.model_copy(update={"repair": repair})
    rig.loop(SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    started = [record.getMessage() for record in caplog.records if record.getMessage().startswith("serve started")]
    assert started == ["serve started; repair: account-short live, clock-reset dry run"]


def test_serve_started_names_no_repair_while_repair_is_off(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    rig.loop(SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    started = [record.getMessage() for record in caplog.records if record.getMessage().startswith("serve started")]
    assert started == ["serve started"]


def test_a_stop_during_the_start_s_lock_wait_is_logged_as_a_stop_not_as_an_unreadable_state(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _started_rig(home_site, tmp_path)
    stop = ClockedStop(rig.clock, waits=100)
    attempts: list[float | None] = []

    @contextmanager
    def stopped_at_start(*, timeout_s: float | None) -> Generator[None]:
        attempts.append(timeout_s)
        if len(attempts) == 2:
            stop.set()  # SIGTERM while the start waits for a lock another command holds
        raise StateLockTimeoutError(rig.store.lock_path, timeout_s=timeout_s or 0)
        yield  # a generator: the refusal comes on entering, as the real lock's does

    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy, lock=stopped_at_start).run(stop)
    # Beside the loop's own "serve started" and "serve stopped", which every run logs.
    lifecycle = {"serve started", "serve stopped"}
    lines = [record for record in caplog.records if record.name == LOOP_LOGGER and record.getMessage() not in lifecycle]
    assert [record.levelno for record in lines] == [logging.INFO]
    assert "stopped while waiting for the state lock at start" in lines[0].getMessage()
    assert ntfy.sent == []
    assert home_site.requests == []


def test_a_stop_during_the_delivery_re_lock_leaves_the_message_for_the_next_start(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    stop = ClockedStop(rig.clock, waits=100)
    attempts: list[float | None] = []

    @contextmanager
    def free_then_held_elsewhere(*, timeout_s: float | None) -> Generator[None]:
        attempts.append(timeout_s)
        if len(attempts) <= 2:
            with rig.store.lock(timeout_s=timeout_s):  # the start and the pass
                yield
            return
        stop.set()  # SIGTERM while the record waits for a lock another command holds
        raise StateLockTimeoutError(rig.store.lock_path, timeout_s=timeout_s or 0)

    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy, lock=free_then_held_elsewhere).run(stop)
    assert len(attempts) == 3
    (line,) = [r for r in caplog.records if r.name == PASS_LOGGER]
    assert line.levelno == logging.WARNING
    assert DELIVERY_NOT_RECORDED_ON_STOP in line.getMessage()
    assert line.__dict__["pass_delivery_recorded"] is False
    assert _failures(caplog) == []
    assert len(ntfy.sent) == 1
    # Not recorded, so the summary is still due: the next start sends it again.
    assert rig.state().first_pass_summary.due


# --- a start that could not read the state ------------------------------------------------------


def test_a_start_that_could_not_read_the_state_adds_the_next_failure_to_the_stored_streak(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    rig.save(lambda s: replace(s, failing_passes=FailingPasses(consecutive=2, since=NOW - 1200)))
    attempts: list[float | None] = []

    @contextmanager
    def busy_at_start(*, timeout_s: float | None) -> Generator[None]:
        attempts.append(timeout_s)
        if len(attempts) == 1:
            raise StateLockTimeoutError(rig.store.lock_path, timeout_s=timeout_s or 0)
        with rig.store.lock(timeout_s=timeout_s):
            yield

    def open_site() -> AbstractContextManager[SiteAccess]:
        raise RuntimeError("the site could not be opened")

    loop = rig.loop(SpyNotifier("ntfy"), lock=busy_at_start, lock_wait_s=0.5, open_site=open_site)
    loop.run(ClockedStop(rig.clock, waits=0))
    # Two in a row were stored before this process started; its first failure is the third.
    assert [r.__dict__["pass_failing_consecutive"] for r in _failures(caplog)] == [3]
    assert rig.state().failing_passes.consecutive == 3
    assert loop.failing_passes.consecutive == 3


# --- the start message (C1 decision 2) ----------------------------------------------------------

TOKEN = "hc-TOKEN-SENTINEL-4711"


def _started_rig(site: FakeSite, tmp_path: Path, *, messages: MessagesSettings | None = None) -> Rig:
    rig = _rig(site, tmp_path)
    rig.settings = rig.settings.model_copy(
        update={
            "messages": messages or every_message(),
            "alerts": AlertSettings(site="home", timezone="Europe/Vienna", min_interval_s=0),
        }
    )
    return rig


def _before_any_read(site: FakeSite, seen: list[int]) -> Callable[[Message], None]:
    """Record how many site requests had been made when each message was sent."""
    return lambda _m: seen.append(len(site.requests))


def test_the_start_message_names_the_gap_since_the_last_completed_pass_in_the_configured_zone(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _started_rig(home_site, tmp_path)
    # NOW is 2026-09-27 16:25 in Vienna; the last pass completed two hours earlier.
    rig.save(lambda s: replace(s, watch=replace(s.watch, last_pass_at=NOW - 7200)))
    seen: list[int] = []
    ntfy = SpyNotifier("ntfy")
    ntfy.on_send = _before_any_read(home_site, seen)
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    start = ntfy.sent[0]
    assert start.subject == "[home] soundtouch-watchdog: started"
    assert (
        start.body == "Was not running from 2026-09-27 14:25 CEST (its last completed pass) to 2026-09-27 16:25 CEST."
    )
    # Sent before the first pass read anything; the pass's own message follows it.
    assert seen[0] == 0
    assert len(ntfy.sent) == 2


def test_the_start_message_says_account_repair_is_latched_off(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _started_rig(home_site, tmp_path)
    detail = "account ...0001, preset repair spread: Kitchen lost a button it held before the write"
    latch = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail=detail)
    rig.save(lambda s: replace(s, account_repairs=replace(s.account_repairs, latch=latch)))
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert ntfy.sent[0].body.splitlines()[1:] == [
        f"Automatic preset repair is latched off since 2026-09-27 16:24 CEST: {detail}. "
        "Reset it with `soundtouch-watchdog repair-reset`."
    ]


def test_the_start_message_names_each_repair_kind_s_mode_before_the_latch(home_site: FakeSite, tmp_path: Path) -> None:
    # Each kind has its own dry run beside the master switch: the start names which kinds write.
    rig = _started_rig(home_site, tmp_path)
    repair = RepairSettings().model_copy(
        update={"enabled": True, "dry_run": False, "kinds": (FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET)}
    )
    rig.settings = rig.settings.model_copy(update={"repair": repair})
    latch = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail="account ...0001: spread")
    rig.save(lambda s: replace(s, account_repairs=replace(s.account_repairs, latch=latch)))
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert ntfy.sent[0].body.splitlines()[1:] == [
        "Repair is on: account-short dry run, clock-reset live.",
        # clock-reset is listed: the start message says the clock repair keeps running.
        "Automatic preset repair is latched off since 2026-09-27 16:24 CEST: account ...0001: spread. "
        "The clock repair is not latched and keeps running. Reset it with `soundtouch-watchdog repair-reset`.",
    ]


def test_a_first_ever_start_says_so(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _started_rig(home_site, tmp_path)
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert ntfy.sent[0].body == "Started at 2026-09-27 16:25 CEST for the first time: no pass has completed before."


def test_an_undelivered_start_message_ends_serve_before_any_pass_having_recorded_nothing(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _started_rig(home_site, tmp_path)
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")  # a corrupt file: its notice rides the start message
    email, ntfy = SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy", fails_with="HTTP 503")
    with pytest.raises(StartMessageUndeliveredError) as raised:
        rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=5))
    assert "email: refused" in str(raised.value)
    assert "ntfy: HTTP 503" in str(raised.value)
    assert (len(email.sent), len(ntfy.sent)) == (1, 1)
    assert home_site.requests == []
    assert _passes(caplog) == []
    state = rig.state()
    assert state.corrupt_notice is not None
    assert state.notifier_health == NotifierHealth.empty()
    assert state.watch.last_pass_at is None
    assert rig.timers.running == 0


def test_a_start_notifier_that_raises_counts_as_undelivered_and_ends_serve_having_recorded_nothing(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _started_rig(home_site, tmp_path)

    def broken(_message: Message) -> None:
        raise RuntimeError(f"could not reach https://hc.example/ping/{TOKEN}")

    with pytest.raises(StartMessageUndeliveredError) as raised:
        rig.loop(SpyNotifier("ntfy", on_send=broken)).run(ClockedStop(rig.clock, waits=5))
    assert "ntfy: the notifier raised RuntimeError" in str(raised.value)
    assert "hc.example" not in str(raised.value)
    assert not any(TOKEN in text for text in _texts(caplog))
    assert home_site.requests == []
    assert _passes(caplog) == []
    assert rig.state().watch.last_pass_at is None
    assert rig.timers.running == 0


def test_a_start_notifier_that_raises_after_another_delivered_does_not_end_serve(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # email took the start message before ntfy raised: a raising notifier is a failed one, so the
    # start message was delivered, its record teaches ntfy one more failure, and serve runs on.
    rig = _started_rig(home_site, tmp_path)

    def broken(_message: Message) -> None:
        raise RuntimeError(f"could not reach https://hc.example/ping/{TOKEN}")

    email = SpyNotifier("email")
    rig.loop(email, SpyNotifier("ntfy", on_send=broken)).run(ClockedStop(rig.clock, waits=0))
    assert email.sent[0].subject == "[home] soundtouch-watchdog: started"
    assert len(email.sent) == 2
    assert len(_passes(caplog)) == 1
    assert rig.state().notifier_health.streaks["ntfy"] == NotifierStreak(
        failures=2, last_reason="the notifier raised RuntimeError"
    )
    assert not any(TOKEN in text for text in _texts(caplog))


def test_no_start_message_is_sent_when_it_is_off(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _started_rig(
        home_site,
        tmp_path,
        messages=_NO_START,
    )
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert len(ntfy.sent) == 1
    assert "Last-known-good taken so far:" in ntfy.sent[0].body
    assert "started" not in ntfy.sent[0].subject


def test_with_start_off_a_corrupt_state_is_reported_alone_where_it_is_carried(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _started_rig(home_site, tmp_path, messages=_messages())  # start off, corrupt_state on
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=1))
    notice = ntfy.sent[0]
    assert notice.subject == "[home] soundtouch-watchdog: the state file was corrupt"
    assert f"moved aside to {rig.store.path.with_name(f'state.json.corrupt-{NOW}')}" in notice.body
    assert notice.urgent
    # Reported once: neither the pass messages nor the state carry it any more.
    assert all("corrupt" not in message.body for message in ntfy.sent[1:])
    assert rig.state().corrupt_notice is None


def test_a_start_message_only_ntfy_carries_ends_serve_when_ntfy_fails(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _started_rig(home_site, tmp_path, messages=_messages(None, {"start": True}))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy", fails_with="HTTP 503")
    with pytest.raises(StartMessageUndeliveredError) as raised:
        rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert raised.value.reasons == {"ntfy": "HTTP 503"}
    assert email.sent == []


def test_a_start_message_email_took_lets_serve_run_and_ntfy_gets_none(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _started_rig(home_site, tmp_path, messages=_messages({"start": True}, None))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy", fails_with="HTTP 503")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert "started" in email.sent[0].subject
    assert all("started" not in message.subject for message in ntfy.sent)


def test_a_corrupt_state_no_notifier_carries_is_settled_at_start(home_site: FakeSite, tmp_path: Path) -> None:
    quiet: dict[str, object] = {"corrupt_state": False}
    rig = _started_rig(home_site, tmp_path, messages=_messages(quiet, quiet))
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert all("corrupt" not in message.body for message in ntfy.sent)
    assert rig.state().corrupt_notice is None


def test_serve_refuses_message_switches_for_a_notifier_it_has_no_port_for(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _started_rig(home_site, tmp_path, messages=_messages(None, None))
    config = serve_config(rig.settings, notifiers=["email", "ntfy"])
    opener = site_opener(transport=home_site.transport(), clock=rig.clock)
    ports = ServePorts(
        open_site=lambda: opener(rig.settings),
        store=rig.store,
        notifiers=(SpyNotifier("email"),),
        clock=rig.clock,
    )
    with pytest.raises(ValueError, match=r"\['email', 'ntfy'\].*\['email'\]"):
        ServeLoop(ports, config)


def test_a_corrupt_state_no_notifier_carries_is_logged_at_start(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    quiet: dict[str, object] = {"corrupt_state": False}
    rig = _started_rig(home_site, tmp_path, messages=_messages(quiet, quiet))
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")
    rig.loop(SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    moved = str(rig.store.path.with_name(f"state.json.corrupt-{NOW}"))
    warned = [r for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    texts = [r.getMessage() for r in warned if r.getMessage().startswith("serve start: the state file was corrupt")]
    assert len(texts) == 1
    assert moved in texts[0]
    assert "no notifier carries corrupt_state" in texts[0]


def test_only_a_notifier_that_carries_the_corrupt_notice_and_took_it_clears_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    split = _messages({"corrupt_state": True}, {"start": True, "corrupt_state": False})
    rig = _started_rig(home_site, tmp_path, messages=split)
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")
    email, ntfy = SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    # ntfy took its start message, but it does not carry the notice: email refused it, so it stays owed.
    assert "started" in ntfy.sent[0].subject
    assert "moved aside" not in ntfy.sent[0].body
    assert rig.state().corrupt_notice is not None
    # A later start with email working reports the notice there, and only then is it cleared.
    mended = SpyNotifier("email")
    rig.loop(mended, SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    assert "moved aside" in mended.sent[0].body
    assert rig.state().corrupt_notice is None


def test_a_corrupt_notice_found_between_the_start_message_and_its_record_is_not_lost(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _started_rig(home_site, tmp_path)
    first = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-100"), found_at=100)
    second = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-200"), found_at=200)
    rig.save(lambda s: replace(s, corrupt_notice=first))

    def another_corruption(_message: Message) -> None:
        if len(ntfy.sent) == 1:
            rig.save(lambda s: replace(s, corrupt_notice=second))

    ntfy = SpyNotifier("ntfy", on_send=another_corruption)
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    start, the_pass = ntfy.sent
    assert "state.json.corrupt-100" in start.body
    assert "state.json.corrupt-200" not in start.body
    # The start's record cleared only the notice it delivered; the first pass's message carries the next.
    assert "state.json.corrupt-200" in the_pass.body
    assert rig.state().corrupt_notice is None


# --- the start message teaches the notifier health ----------------------------------------------

FORBIDDEN = "HTTP 403"


def _ntfy_failed(rig: Rig, failures: int) -> None:
    """The state an earlier serve left: a pass two hours ago, and ntfy refused ``failures`` messages in a row."""
    streak = NotifierHealth({"ntfy": NotifierStreak(failures, FORBIDDEN)})
    rig.save(lambda s: replace(s, watch=replace(s.watch, last_pass_at=NOW - 7200), notifier_health=streak))


SERVICE_DOWN = AlertKey(FindingKind.SERVICE_DOWN, "service")
NO_SUMMARY: dict[str, object] = {"first_pass_summary": False}


def _messages(email: dict[str, object] | None = None, ntfy: dict[str, object] | None = None) -> MessagesSettings:
    # start off unless asked for, as the base _settings has it: these tests count pass messages.
    return every_message({"email": {"start": False, **(email or {})}, "ntfy": {"start": False, **(ntfy or {})}})


ALL_OFF: dict[str, object] = dict.fromkeys(
    (
        "start",
        "corrupt_state",
        "alerts",
        "recoveries",
        "first_pass_summary",
        "failing_passes",
        "passes_complete_again",
        "repairs",
        "wifi_report",
    ),
    False,
)


def _service_up(site: FakeSite) -> None:
    site.service_up = True


def _not_alerted(rig: Rig) -> bool:
    state = rig.state().watch.keys.get(SERVICE_DOWN)
    return state is None or not state.alerted


def test_a_recovery_switched_off_for_email_still_reaches_ntfy(home_site: FakeSite, tmp_path: Path) -> None:
    messages = _messages({"recoveries": False, **NO_SUMMARY}, NO_SUMMARY)
    rig = _rig(home_site, tmp_path, service_down=1, messages=messages)
    home_site.service_up = False
    email = SpyNotifier("email")
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: _service_up(home_site))
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=1))
    assert [m.urgent for m in email.sent] == [True]  # the alert only
    assert [m.urgent for m in ntfy.sent] == [True, False]  # the alert, then its recovery
    assert _not_alerted(rig)


def test_serve_warns_at_start_when_every_message_is_switched_off_and_keeps_running(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages(ALL_OFF, ALL_OFF))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=1))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "[watchdog.messages]" in r.getMessage()]
    assert len(warnings) == 1
    assert (email.sent, ntfy.sent) == ([], [])
    assert _passes(caplog)


def test_serve_does_not_warn_when_one_message_is_switched_on(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages())
    rig.loop(SpyNotifier("email"), SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    assert not [r for r in caplog.records if "[watchdog.messages]" in r.getMessage()]


def test_a_notifier_with_nothing_to_carry_is_sent_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages({"alerts": False}))
    home_site.service_up = False
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert email.sent == []
    assert len(ntfy.sent) == 1


def _email_failed(rig: Rig, failures: int) -> None:
    """The state an earlier serve left: a pass two hours ago, and email refused ``failures`` messages in a row."""
    streak = NotifierHealth({"email": NotifierStreak(failures, FORBIDDEN)})
    rig.save(lambda s: replace(s, watch=replace(s.watch, last_pass_at=NOW - 7200), notifier_health=streak))


def test_a_notifier_with_every_switch_off_loses_its_failing_streak_and_nobody_is_told_of_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages(ALL_OFF, None))
    _email_failed(rig, 3)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=300))
    assert email.sent == []
    assert "email" not in rig.state().notifier_health.streaks
    assert not [m for m in ntfy.sent if "notifier" in m.body and "in a row failed" in m.body]


def test_a_notifier_carrying_one_part_keeps_its_streak_when_sent_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    only_corrupt_notice = {**ALL_OFF, "corrupt_state": True}
    rig = _rig(home_site, tmp_path, messages=_messages(only_corrupt_notice, None))
    _email_failed(rig, 1)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=3))
    assert rig.state().notifier_health.streaks["email"].failures >= 1


def test_a_kind_muted_for_email_alerts_through_ntfy_only(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages({"muted_kinds": ["service-down"]}))
    home_site.service_up = False
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert email.sent == []
    assert "service-down" in ntfy.sent[0].body
    assert rig.state().watch.keys[SERVICE_DOWN].alerted


def test_a_kind_muted_everywhere_is_counted_never_held_and_never_sent(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    muted: dict[str, object] = {"muted_kinds": ["service-down"]}
    rig = _rig(home_site, tmp_path, service_down=1, hold_s=300, messages=_messages(muted, muted))
    home_site.service_up = False
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=2))
    assert email.sent == [] == ntfy.sent
    assert [kind for kind, _ in _passes(caplog)] == ["station", "site", "site"]  # no recheck pass
    key = rig.state().watch.keys[SERVICE_DOWN]
    assert (key.streak, key.alerted, key.confirm_at) == (3, False, None)


def test_an_alert_one_carrier_took_is_recorded_and_the_heartbeat_follows(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1)
    home_site.service_up = False
    heartbeat = SpyHeartbeat()
    notifiers = (SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy"))
    rig.loop(*notifiers, heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=0))
    assert rig.state().watch.keys[SERVICE_DOWN].alerted
    assert heartbeat.beats == 1


def test_an_alert_only_a_failing_notifier_carried_stays_due_and_stops_the_heartbeat(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages(None, {"alerts": False}))
    home_site.service_up = False
    heartbeat = SpyHeartbeat()
    ntfy = SpyNotifier("ntfy")
    rig.loop(SpyNotifier("email", fails_with="refused"), ntfy, heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=0))
    assert ntfy.sent == []
    assert _not_alerted(rig)
    assert heartbeat.beats == 0


def test_a_notice_one_notifier_took_does_not_beat_for_an_alert_only_a_failing_one_carried(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages({"corrupt_state": False}, {"alerts": False}))
    first = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-100"), found_at=100)
    second = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-200"), found_at=200)
    rig.save(lambda s: replace(s, corrupt_notice=first))
    home_site.service_up = False
    heartbeat = SpyHeartbeat()

    def another_corruption(_message: Message) -> None:
        # Found while the start message is sent, so it rides the pass instead.
        if len(ntfy.sent) == 1:
            rig.save(lambda s: replace(s, corrupt_notice=second))

    ntfy = SpyNotifier("ntfy", on_send=another_corruption)
    rig.loop(SpyNotifier("email", fails_with="refused"), ntfy, heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=0))
    assert "state.json.corrupt-200" in ntfy.sent[1].body  # the pass carried the notice, not the alert
    assert rig.state().corrupt_notice is None
    assert _not_alerted(rig)
    assert heartbeat.beats == 0


def test_a_recovery_no_notifier_carries_is_settled_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    no_recovery = {"recoveries": False, **NO_SUMMARY}
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages(no_recovery, no_recovery))
    home_site.service_up = False
    email = SpyNotifier("email", on_send=lambda _m: _service_up(home_site))
    ntfy = SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=2))
    assert (len(email.sent), len(ntfy.sent)) == (1, 1)  # the alert; no recovery, and none owed later
    assert _not_alerted(rig)


def test_a_first_pass_summary_no_notifier_carries_is_settled_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages(NO_SUMMARY, NO_SUMMARY))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert email.sent == [] == ntfy.sent
    assert rig.state().first_pass_summary.delivered


def test_a_corrupt_notice_no_notifier_carries_is_cleared_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    off: dict[str, object] = {"corrupt_state": False, **NO_SUMMARY}
    # ntfy carries the start message (without the notice), so a start message is sent to find the second one during.
    rig = _rig(home_site, tmp_path, messages=_messages(off, {**off, "start": True}))
    first = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-100"), found_at=100)
    second = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-200"), found_at=200)
    rig.save(lambda s: replace(s, corrupt_notice=first))

    def another_corruption(_message: Message) -> None:
        # Found while the start message is sent, so it is the pass that owes it.
        if len(ntfy.sent) == 1:
            rig.save(lambda s: replace(s, corrupt_notice=second))

    ntfy = SpyNotifier("ntfy", on_send=another_corruption)
    rig.loop(SpyNotifier("email"), ntfy).run(ClockedStop(rig.clock, waits=0))
    assert len(ntfy.sent) == 1  # the start message; the pass carried nothing
    assert rig.state().corrupt_notice is None


def test_a_corrupt_notice_no_notifier_carries_is_logged_by_the_pass(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    off: dict[str, object] = {"corrupt_state": False, **NO_SUMMARY}
    rig = _rig(home_site, tmp_path, messages=_messages(off, {**off, "start": True}))
    first = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-100"), found_at=100)
    second = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-200"), found_at=200)
    rig.save(lambda s: replace(s, corrupt_notice=first))

    def another_corruption(_message: Message) -> None:
        if len(ntfy.sent) == 1:
            rig.save(lambda s: replace(s, corrupt_notice=second))

    ntfy = SpyNotifier("ntfy", on_send=another_corruption)
    rig.loop(SpyNotifier("email"), ntfy).run(ClockedStop(rig.clock, waits=0))
    texts = [r.getMessage() for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    in_pass = [t for t in texts if t.startswith("pass: the state file was corrupt")]
    assert len(in_pass) == 1
    assert "state.json.corrupt-200" in in_pass[0]
    assert "no notifier carries corrupt_state" in in_pass[0]


def test_passes_complete_again_no_notifier_carries_is_settled_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    off: dict[str, object] = {"passes_complete_again": False, **NO_SUMMARY}
    rig = _rig(home_site, tmp_path, messages=_messages(off, off))
    rig.save(lambda s: replace(s, failing_passes=FailingPasses(consecutive=3, since=NOW - 1800, reported=NOW - 1800)))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    loop = rig.loop(email, ntfy)
    loop.run(ClockedStop(rig.clock, waits=1))
    assert email.sent == [] == ntfy.sent
    assert rig.state().failing_passes == FailingPasses()
    assert loop.failing_passes == FailingPasses()


# --- clock repair reports -----------------------------------------------------------------------

REPAIRED = ClockRepairRecord(
    at=NOW - 60,
    result=ClockRepairResult.HELD,
    clock_before=1_420_070_405,
    source="ntp.example",
    clock_after=NOW - 40,
    detail="ntp.example rc 0",
    reported=False,
)


def _repaired(rig: Rig, record: ClockRepairRecord = REPAIRED) -> None:
    """The state a pass's repair step left: one attempt on speaker ONE, not yet reported."""
    rig.save(lambda s: replace(s, clock_repairs={ONE: record}))


def _reports(notifier: SpyNotifier) -> list[Message]:
    return [m for m in notifier.sent if "Clock repairs:" in m.body]


def test_a_delivered_clock_repair_report_is_marked_and_not_sent_again(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages(NO_SUMMARY, NO_SUMMARY))
    _repaired(rig)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=2))
    assert (len(_reports(email)), len(_reports(ntfy))) == (1, 1)
    assert "  Speaker 1: held" in ntfy.sent[0].body.splitlines()
    assert rig.state().clock_repairs[ONE] == replace(REPAIRED, reported=True)


def test_an_undelivered_clock_repair_report_is_sent_again_until_it_is_delivered(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages(NO_SUMMARY, NO_SUMMARY))
    _repaired(rig)

    def fixed_after_the_first(_message: Message) -> None:
        if len(ntfy.sent) == 2:
            ntfy.fails_with = None

    ntfy = SpyNotifier("ntfy", fails_with="refused", on_send=fixed_after_the_first)
    loop = rig.loop(ntfy)
    loop.run(ClockedStop(rig.clock, waits=0))
    assert len(_reports(ntfy)) == 1
    assert rig.state().clock_repairs[ONE] == REPAIRED  # still owed
    loop.run(ClockedStop(rig.clock, waits=1))
    assert len(_reports(ntfy)) == 2  # sent again, then never after it was delivered
    assert rig.state().clock_repairs[ONE].reported


def test_the_repairs_switch_off_for_email_still_reaches_ntfy(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages({"repairs": False, **NO_SUMMARY}, NO_SUMMARY))
    _repaired(rig)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert email.sent == []
    assert len(_reports(ntfy)) == 1
    assert rig.state().clock_repairs[ONE].reported
    assert not [r for r in caplog.records if "no notifier carries repairs" in r.getMessage()]


def test_on_error_a_repair_that_worked_is_settled_unsent_and_noted_without_a_warning(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    quiet: dict[str, object] = {"repairs": "on_error", **NO_SUMMARY}
    rig = _rig(home_site, tmp_path, messages=_messages(quiet, quiet))
    _repaired(rig)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    with caplog.at_level(logging.INFO):
        rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=1))
    assert email.sent == [] == ntfy.sent
    assert rig.state().clock_repairs[ONE] == replace(REPAIRED, reported=True)
    [note] = [r for r in caplog.records if "report(s) settled unsent" in r.getMessage()]
    assert (note.levelno, note.__dict__["clock_reports_unsent"]) == (logging.INFO, [f"{ONE} at {NOW - 60}: held"])


def test_on_error_a_repair_that_failed_is_sent(home_site: FakeSite, tmp_path: Path) -> None:
    quiet: dict[str, object] = {"repairs": "on_error", **NO_SUMMARY}
    rig = _rig(home_site, tmp_path, messages=_messages(quiet, quiet))
    _repaired(rig, replace(REPAIRED, result=ClockRepairResult.DID_NOT_HOLD))
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert len(_reports(ntfy)) == 1


@pytest.mark.parametrize(
    ("clock", "wedge"),
    [
        (ClockRepairResult.DID_NOT_HOLD, WedgeResult.HELD),
        (ClockRepairResult.HELD, WedgeResult.DID_NOT_HOLD),
    ],
    ids=["the-clock-is-told", "the-press-is-told"],
)
def test_a_repair_that_was_sent_does_not_hide_another_kind_of_the_same_speaker_and_moment(
    home_site: FakeSite,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    clock: ClockRepairResult,
    wedge: WedgeResult,
) -> None:
    quiet: dict[str, object] = {"repairs": "on_error", **NO_SUMMARY}
    rig = _rig(home_site, tmp_path, messages=_messages(quiet, quiet))
    _repaired(rig, replace(REPAIRED, result=clock))
    pressed = WedgeRecord(at=REPAIRED.at, name="Speaker 1", account=None, result=wedge, after=AfterPress.STANDBY)
    rig.save(lambda s: replace(s, account_repairs=replace(s.account_repairs, wedges={ONE: pressed})))
    ntfy = SpyNotifier("ntfy")
    with caplog.at_level(logging.INFO):
        rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert len(ntfy.sent) == 1
    [note] = [r for r in caplog.records if "report(s) settled unsent" in r.getMessage()]
    unsent = "wedge_reports_unsent" if wedge is WedgeResult.HELD else "clock_reports_unsent"
    assert note.__dict__[unsent] == [f"{ONE} at {NOW - 60}: held"]


def test_on_error_a_restart_sends_nothing_and_a_start_after_an_outage_does(home_site: FakeSite, tmp_path: Path) -> None:
    quiet: dict[str, object] = {"start": "on_error", **NO_SUMMARY}
    rig = _started_rig(home_site, tmp_path, messages=_messages(quiet, quiet))
    started: list[int] = []
    for wait_s in (0, 600, 3601):
        rig.clock.advance(wait_s)
        ntfy = SpyNotifier("ntfy")
        rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
        started.append(sum("started" in m.subject for m in ntfy.sent))
    assert started == [0, 0, 1]


def test_on_error_a_start_whose_clock_is_behind_the_last_pass_is_sent_and_says_the_gap_is_not_known(
    home_site: FakeSite, tmp_path: Path
) -> None:
    quiet: dict[str, object] = {"start": "on_error", **NO_SUMMARY}
    rig = _started_rig(home_site, tmp_path, messages=_messages(quiet, quiet))
    rig.save(lambda s: replace(s, watch=replace(s.watch, last_pass_at=NOW + 7200)))
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert ntfy.sent[0].body.splitlines()[0] == (
        "Started at 2026-09-27 16:25 CEST; how long it was not running is not known: its last completed "
        "pass is dated later, 2026-09-27 18:25 CEST."
    )


@pytest.mark.parametrize(
    ("last_pass_at", "gap"),
    [(None, "no pass has completed before"), (NOW - 600, "the last pass completed 600 s before")],
    ids=["the-first-start", "a-short-stop"],
)
def test_on_error_a_start_not_sent_since_nothing_was_wrong_is_logged_with_its_gap(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, last_pass_at: int | None, gap: str
) -> None:
    levels = _messages({"start": "on_error", **NO_SUMMARY}, {"start": "never", **NO_SUMMARY})
    rig = _started_rig(home_site, tmp_path, messages=levels)
    rig.save(lambda s: replace(s, watch=replace(s.watch, last_pass_at=last_pass_at)))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    with caplog.at_level(logging.INFO):
        rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert email.sent == [] == ntfy.sent
    [line] = [r for r in caplog.records if "no start message is sent" in r.getMessage()]
    assert line.levelno == logging.INFO
    assert line.getMessage() == (
        f"serve start: no start message is sent: nothing was wrong, and start is on_error; {gap}"
    )


@pytest.mark.parametrize(
    ("email", "sent"), [("never", 0), ("always", 1)], ids=["nobody-carries-it", "somebody-is-sent-it"]
)
def test_a_start_that_is_sent_or_switched_off_is_not_logged_as_one_with_nothing_wrong(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, email: str, sent: int
) -> None:
    ntfy = "never" if email == "never" else "on_error"
    levels = _messages({"start": email, **NO_SUMMARY}, {"start": ntfy, **NO_SUMMARY})
    rig = _started_rig(home_site, tmp_path, messages=levels)
    mail = SpyNotifier("email")
    with caplog.at_level(logging.INFO):
        rig.loop(mail, SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    assert sum("started" in m.subject for m in mail.sent) == sent
    assert not [r for r in caplog.records if "no start message is sent" in r.getMessage()]


# --- what the shipped levels send ---------------------------------------------------------------


def _shipped_rig(site: FakeSite, tmp_path: Path, *, messages: MessagesSettings | None = None) -> Rig:
    """A rig at the shipped levels, thresholds, confirm hold and hourly floor."""
    hold_s = AlertSettings().confirm_hold_s
    return _rig(site, tmp_path, hold_s=hold_s, floor_s=None, messages=messages or MessagesSettings())


def test_the_shipped_levels_send_an_alert_and_its_recovery_and_nothing_else(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _shipped_rig(home_site, tmp_path)
    home_site.service_up = False
    email = SpyNotifier("email", on_send=lambda _m: _service_up(home_site))
    ntfy = SpyNotifier("ntfy")
    rig.loop(email, ntfy, holds=True).run(ClockedStop(rig.clock, waits=30))
    for notifier in (email, ntfy):
        assert [m.urgent for m in notifier.sent] == [True, False]
    assert _not_alerted(rig)


def test_the_shipped_levels_send_a_failing_streak_and_its_end_and_nothing_else(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _shipped_rig(home_site, tmp_path)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    loop = rig.loop(email, ntfy, open_site=_failing_first(rig, 4, error="down"))
    loop.run(ClockedStop(rig.clock, waits=30))
    for notifier in (email, ntfy):
        report, recovered = notifier.sent
        assert report.subject.endswith("3 passes failed in a row")
        assert recovered.subject.endswith("passes complete again")


def test_the_shipped_levels_send_a_corrupt_file_found_before_the_start_and_one_found_after_it(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _shipped_rig(home_site, tmp_path)
    before = _corrupt(rig)
    after = CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-200"), found_at=200)
    rig.save(lambda s: replace(s, corrupt_notice=before))

    def another_corruption(_message: Message) -> None:
        # Found while the start message is sent, so it is the pass that tells of it.
        if len(ntfy.sent) == 1:
            rig.save(lambda s: replace(s, corrupt_notice=after))

    ntfy = SpyNotifier("ntfy", on_send=another_corruption)
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=1))
    start, in_pass = ntfy.sent
    assert "state.json.corrupt-100" in start.body
    assert "state.json.corrupt-200" in in_pass.body
    assert rig.state().corrupt_notice is None
    assert not [r for r in caplog.records if "no notifier carries corrupt_state" in r.getMessage()]


def test_a_start_is_sent_only_after_the_configured_outage(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _shipped_rig(home_site, tmp_path, messages=MessagesSettings(start_outage_s=7200))
    started: list[int] = []
    for wait_s in (0, 5000, 7201):
        rig.clock.advance(wait_s)
        ntfy = SpyNotifier("ntfy")
        rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
        started.append(len(ntfy.sent))
    assert started == [0, 0, 1]


def _clock_repair_ended(rig: Rig, result: str) -> None:
    _repaired(rig, replace(REPAIRED, result=ClockRepairResult(result)))


def _preset_repair_ended(rig: Rig, result: str) -> None:
    record = AccountRepairRecord(
        at=NOW - 60,
        result=RepairResult(result),
        target=ONE,
        writes=(),
        before={},
        after={},
        pending_verify=(),
        detail="",
    )
    rig.save(lambda s: replace(s, account_repairs=replace(s.account_repairs, records={"1000001": record})))


def _press_ended(rig: Rig, result: str) -> None:
    after = None if result == WedgeResult.DRY_RUN else AfterPress.STANDBY
    record = WedgeRecord(at=NOW - 60, name="Speaker 1", account=None, result=WedgeResult(result), after=after)
    rig.save(lambda s: replace(s, account_repairs=replace(s.account_repairs, wedges={ONE: record})))


@pytest.mark.parametrize("result", ["did-not-hold", "dry-run"])
@pytest.mark.parametrize(
    "ended", [_clock_repair_ended, _preset_repair_ended, _press_ended], ids=["clock", "preset", "press"]
)
def test_the_shipped_levels_send_a_failed_repair_and_a_dry_run_and_do_not_log_them_as_unsent(
    home_site: FakeSite,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    ended: Callable[[Rig, str], None],
    result: str,
) -> None:
    rig = _shipped_rig(home_site, tmp_path)
    ended(rig, result)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    with caplog.at_level(logging.INFO):
        rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=1))
    for notifier in (email, ntfy):
        [report] = notifier.sent
        assert result in report.body
    assert not [r for r in caplog.records if "settled unsent" in r.getMessage()]


def test_a_clock_repair_report_no_notifier_carries_is_settled_at_once_and_logged(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    off: dict[str, object] = {"repairs": False, **NO_SUMMARY}
    rig = _rig(home_site, tmp_path, messages=_messages(off, off))
    _repaired(rig)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert email.sent == [] == ntfy.sent
    assert rig.state().clock_repairs[ONE] == replace(REPAIRED, reported=True)
    warnings = [r for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    [warning] = [r for r in warnings if "no notifier carries repairs" in r.getMessage()]
    assert warning.__dict__["clock_reports_unsent"] == [f"{ONE} at {NOW - 60}: held"]


def test_a_newer_repair_written_during_the_delivery_stays_owed(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages(NO_SUMMARY, NO_SUMMARY))
    _repaired(rig)
    newer = replace(REPAIRED, at=NOW + 1, result=ClockRepairResult.DID_NOT_HOLD)

    def repaired_again(_message: Message) -> None:
        rig.save(lambda s: replace(s, clock_repairs={ONE: newer}))

    ntfy = SpyNotifier("ntfy", on_send=repaired_again)
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert "  Speaker 1: held" in ntfy.sent[0].body.splitlines()
    assert rig.state().clock_repairs[ONE] == newer  # compare and mark: the newer attempt is still owed


def test_a_repair_a_killed_pass_left_in_progress_is_reported_as_interrupted(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages(NO_SUMMARY, NO_SUMMARY))
    _repaired(rig, replace(REPAIRED, result=ClockRepairResult.IN_PROGRESS, source=None, clock_after=None))
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert "  Speaker 1: interrupted" in ntfy.sent[0].body.splitlines()
    stored = rig.state().clock_repairs[ONE]
    assert (stored.result, stored.reported) == (ClockRepairResult.INTERRUPTED, True)


def test_a_notifier_sent_nothing_keeps_its_failing_streak(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages(None, {"alerts": False}))
    _ntfy_failed(rig, 2)
    home_site.service_up = False
    rig.loop(SpyNotifier("email"), SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    assert rig.state().notifier_health.streaks["ntfy"].failures == 2


def test_a_start_message_delivered_through_a_notifier_ends_its_failing_streak(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The owner fixed ntfy's token after a 403: the start message is the first delivery through it.
    rig = _started_rig(home_site, tmp_path)
    _ntfy_failed(rig, 1)
    stop = ClockedStop(rig.clock, waits=0)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy", on_send=lambda _m: stop.set())
    rig.loop(email, ntfy).run(stop)
    assert _passes(caplog) == []
    assert [message.subject for message in ntfy.sent] == ["[home] soundtouch-watchdog: started"]
    assert rig.state().notifier_health == NotifierHealth.empty()


def test_a_notifier_the_start_message_failed_through_counts_one_more_failure(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _started_rig(home_site, tmp_path)
    _ntfy_failed(rig, 1)
    stop = ClockedStop(rig.clock, waits=0)
    email = SpyNotifier("email", on_send=lambda _m: stop.set())
    rig.loop(email, SpyNotifier("ntfy", fails_with=FORBIDDEN)).run(stop)
    assert _passes(caplog) == []
    assert rig.state().notifier_health == NotifierHealth({"ntfy": NotifierStreak(2, FORBIDDEN)})


def test_after_a_notifier_was_fixed_the_start_ends_its_streak_before_a_pass_with_nothing_to_send(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _started_rig(
        home_site,
        tmp_path,
        messages=_NO_START,
    )
    # The earlier serve: its first pass's summary reached email while ntfy answered 403.
    rig.loop(SpyNotifier("email"), SpyNotifier("ntfy", fails_with=FORBIDDEN)).run(ClockedStop(rig.clock, waits=0))
    assert rig.state().notifier_health == NotifierHealth({"ntfy": NotifierStreak(1, FORBIDDEN)})
    # The token fixed, serve starts again two hours later with its start message on.
    rig.clock.advance(7200)
    rig.settings = rig.settings.model_copy(update={"messages": every_message()})
    caplog.clear()
    ntfy = SpyNotifier("ntfy")
    rig.loop(SpyNotifier("email"), ntfy).run(ClockedStop(rig.clock, waits=0))
    # Its one pass had nothing to send, so only the start message went through ntfy.
    assert [r.__dict__["pass_delivered"] for r in caplog.records if r.name == PASS_LOGGER] == [None]
    assert [message.subject for message in ntfy.sent] == ["[home] soundtouch-watchdog: started"]
    state = rig.state()
    assert state.watch.last_pass_at == NOW + 7200
    assert state.notifier_health == NotifierHealth.empty()


def test_a_start_message_whose_record_missed_the_lock_is_logged_and_serve_runs_on(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, max_parallel=16)
    rig.settings = rig.settings.model_copy(update={"messages": every_message()})
    _ntfy_failed(rig, 1)
    release, hold = _held_elsewhere(rig.store)
    stop = ClockedStop(rig.clock, waits=0)

    def held_from_here(_message: Message) -> None:
        stop.set()
        hold()

    loop = rig.loop(SpyNotifier("ntfy", on_send=held_from_here), lock_wait_s=0.2)
    try:
        worker = _run_in_thread(loop, stop)
        hung = worker.is_alive()
    finally:
        release.set()
    assert not hung, "the start's record waited past its bound"
    assert rig.exits == []
    warnings = [r.getMessage() for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    assert any("the start message was delivered, its delivery not recorded" in line for line in warnings)
    # Nothing was recorded: the next message through ntfy teaches its health.
    assert rig.state().notifier_health == NotifierHealth({"ntfy": NotifierStreak(1, FORBIDDEN)})


# --- the failing-pass self-report (plan decision 8) ---------------------------------------------


def _failing_first(rig: Rig, passes: int, *, error: str) -> Callable[[], AbstractContextManager[SiteAccess]]:
    opener = site_opener(transport=rig.site.transport(), clock=rig.clock)
    opened: list[int] = []

    def open_site() -> AbstractContextManager[SiteAccess]:
        opened.append(len(opened))
        if len(opened) <= passes:
            raise RuntimeError(error)
        return opener(rig.settings)

    return open_site


def _texts(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every log line's message and every extra field it carries, as text (not the test server's own)."""
    return [
        text
        for record in caplog.records
        if record.name != "werkzeug"
        for text in (record.getMessage(), *(str(value) for value in record.__dict__.values()))
    ]


def test_the_failing_report_is_sent_at_the_configured_number_of_passes(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    rig.settings = rig.settings.model_copy(
        update={"alerts": rig.settings.alerts.model_copy(update={"failing_passes_reported_at": 2})}
    )
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy, open_site=_failing_first(rig, 2, error="boom")).run(ClockedStop(rig.clock, waits=2))
    assert ntfy.sent[0].subject == "[home] soundtouch-watchdog: 2 passes failed in a row"


def test_three_failing_passes_send_one_report_naming_the_error_and_the_next_completed_pass_the_recovery(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    error = f"could not reach https://hc.example/ping/{TOKEN}"
    ntfy = SpyNotifier("ntfy")
    loop = rig.loop(ntfy, open_site=_failing_first(rig, 4, error=error))
    loop.run(ClockedStop(rig.clock, waits=4))
    report, recovered = ntfy.sent
    assert report.subject == "[home] soundtouch-watchdog: 3 passes failed in a row"
    assert report.urgent
    assert "RuntimeError: could not reach https://hc.example/..." in report.body
    # The fourth failure sends nothing more; the fifth pass completes and carries the recovery.
    assert recovered.subject.endswith("; passes complete again")
    assert recovered.body.startswith("Passes complete again, after 4 failed in a row.")
    assert "Last-known-good taken so far:" in recovered.body
    assert all(TOKEN not in message.body for message in ntfy.sent)
    assert all(TOKEN not in record.__dict__["pass_error"] for record in _failures(caplog))
    assert not any(TOKEN in text for text in _texts(caplog))
    assert rig.state().failing_passes == FailingPasses()
    assert loop.failing_passes == FailingPasses()


def test_the_report_is_marked_in_the_state_once_delivered(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    loop = rig.loop(SpyNotifier("ntfy"), open_site=_failing_first(rig, 99, error="down"))
    loop.run(ClockedStop(rig.clock, waits=2))
    assert rig.state().failing_passes == FailingPasses(consecutive=3, since=NOW, reported=NOW)


def test_an_undelivered_report_is_sent_again_by_the_next_failing_pass(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    answers = iter(["refused", None])
    ntfy = SpyNotifier("ntfy")
    ntfy.on_send = lambda _m: setattr(ntfy, "fails_with", next(answers, None))
    loop = rig.loop(ntfy, open_site=_failing_first(rig, 99, error="down"))
    loop.run(ClockedStop(rig.clock, waits=4))
    subjects = [message.subject for message in ntfy.sent]
    assert subjects == [
        "[home] soundtouch-watchdog: 3 passes failed in a row",
        "[home] soundtouch-watchdog: 4 passes failed in a row",
    ]
    assert rig.state().failing_passes == FailingPasses(consecutive=5, since=NOW, reported=NOW)


def test_an_undelivered_recovery_stays_owed_in_the_state_across_a_restart(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    rig.save(lambda s: replace(s, failing_passes=FailingPasses(consecutive=3, since=NOW - 1800, reported=NOW - 1800)))
    answers = iter(["refused", None])
    ntfy = SpyNotifier("ntfy")
    ntfy.on_send = lambda _m: setattr(ntfy, "fails_with", next(answers, None))
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    # The pass completed, so the streak is over, but nobody was told: the state still owes it.
    assert rig.state().failing_passes == FailingPasses(reported=NOW - 1800)
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=1))
    first, second = ntfy.sent[:2]
    assert first.body.startswith("Passes complete again, after 3 failed in a row.")
    assert second.body.startswith("Passes complete again.")
    assert "Passes complete again" not in "".join(message.body for message in ntfy.sent[2:])
    assert rig.state().failing_passes == FailingPasses()


def test_a_start_that_could_not_read_the_state_still_reports_at_the_third_failure_of_the_stored_streak(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Two failures were stored before this process started, and its start could not read them;
    # its first failure persists over the stored streak, reads 3, and sends the report there.
    rig = _rig(home_site, tmp_path)
    rig.save(lambda s: replace(s, failing_passes=FailingPasses(consecutive=2, since=NOW - 1200)))
    attempts: list[float | None] = []

    @contextmanager
    def busy_at_start(*, timeout_s: float | None) -> Generator[None]:
        attempts.append(timeout_s)
        if len(attempts) == 1:
            raise StateLockTimeoutError(rig.store.lock_path, timeout_s=timeout_s or 0)
        with rig.store.lock(timeout_s=timeout_s):
            yield

    ntfy = SpyNotifier("ntfy")
    loop = rig.loop(ntfy, lock=busy_at_start, lock_wait_s=0.5, open_site=_failing_first(rig, 99, error="down"))
    loop.run(ClockedStop(rig.clock, waits=0))
    assert [message.subject for message in ntfy.sent] == ["[home] soundtouch-watchdog: 3 passes failed in a row"]
    assert rig.state().failing_passes == FailingPasses(consecutive=3, since=NOW - 1200, reported=NOW - 1200)


def test_while_no_state_can_be_read_the_report_counts_this_process_s_failures_alone(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # A directory where the state file should be, so neither the start nor any
    # failure can read the stored streak. The report comes at this process's third failure: late
    # by whatever streak was stored, never early, never lost.
    rig = _rig(home_site, tmp_path)
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.mkdir()
    ntfy = SpyNotifier("ntfy")
    loop = rig.loop(ntfy)
    loop.run(ClockedStop(rig.clock, waits=3))
    assert [message.subject for message in ntfy.sent] == ["[home] soundtouch-watchdog: 3 passes failed in a row"]
    assert loop.failing_passes == FailingPasses(consecutive=4, since=NOW, reported=NOW)


def _busy_lock(rig: Rig, busy: list[bool]) -> Callable[..., AbstractContextManager[None]]:
    """The real lock, refused whenever ``busy[0]`` is set: held elsewhere past the bound."""

    @contextmanager
    def lock(*, timeout_s: float | None) -> Generator[None]:
        if busy[0]:
            raise StateLockTimeoutError(rig.store.lock_path, timeout_s=timeout_s or 0)
        with rig.store.lock(timeout_s=timeout_s):
            yield

    return lock


def _refuse_a_second_report(ntfy: SpyNotifier) -> Callable[[Message], None]:
    """Take the first failing-pass report and refuse any report after it; take everything else."""

    def answer(message: Message) -> None:
        reports = [sent for sent in ntfy.sent if "failed in a row" in sent.subject]
        ntfy.fails_with = "refused" if "failed in a row" in message.subject and len(reports) > 1 else None

    return answer


def test_a_report_delivered_while_the_lock_was_busy_is_not_forgotten_by_the_next_persisted_failure(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Failures 1 and 2 are persisted. The third pass finds the lock busy: its report is delivered
    # and marked in memory only. The fourth failure is persisted over the stored (2, not reported):
    # the mark must survive that, so no second report is sent (here it would be refused), and the
    # completed fifth pass carries the recovery.
    rig = _rig(home_site, tmp_path)
    busy = [False]
    opener = site_opener(transport=rig.site.transport(), clock=rig.clock)
    opened: list[int] = []

    def open_site() -> AbstractContextManager[SiteAccess]:
        opened.append(len(opened))
        busy[0] = len(opened) == 3
        if len(opened) in {1, 2, 4}:
            raise RuntimeError("down")
        return opener(rig.settings)

    ntfy = SpyNotifier("ntfy")
    ntfy.on_send = _refuse_a_second_report(ntfy)
    loop = rig.loop(ntfy, lock=_busy_lock(rig, busy), lock_wait_s=0.5, open_site=open_site)
    loop.run(ClockedStop(rig.clock, waits=4))
    subjects = [message.subject for message in ntfy.sent]
    assert subjects[0] == "[home] soundtouch-watchdog: 3 passes failed in a row"
    assert [subject for subject in subjects if "failed in a row" in subject] == [subjects[0]]
    assert ntfy.sent[-1].body.startswith("Passes complete again, after 4 failed in a row.")
    assert rig.state().failing_passes == FailingPasses()
    assert loop.failing_passes == FailingPasses()


def test_a_report_delivered_before_the_stored_streak_was_known_is_not_sent_again_once_it_is(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The restart window: the start and passes 1 to 3 find the lock busy, so the report goes out
    # at this process's third failure, marked in memory only. The fourth failure is the first to
    # persist, over the stored streak: it keeps the mark, and the fifth pass carries the recovery.
    rig = _rig(home_site, tmp_path)
    busy = [True]
    opener = site_opener(transport=rig.site.transport(), clock=rig.clock)
    opened: list[int] = []

    def open_site() -> AbstractContextManager[SiteAccess]:
        opened.append(len(opened))
        busy[0] = len(opened) <= 3
        if len(opened) == 4:
            raise RuntimeError("down")
        return opener(rig.settings)

    ntfy = SpyNotifier("ntfy")
    loop = rig.loop(ntfy, lock=_busy_lock(rig, busy), lock_wait_s=0.5, open_site=open_site)
    loop.run(ClockedStop(rig.clock, waits=4))
    subjects = [message.subject for message in ntfy.sent]
    assert [subject for subject in subjects if "failed in a row" in subject] == [
        "[home] soundtouch-watchdog: 3 passes failed in a row"
    ]
    assert ntfy.sent[-1].body.startswith("Passes complete again, after 4 failed in a row.")
    assert rig.state().failing_passes == FailingPasses()


# --- the report mark names its streak -----------------------------------------------------------
#
# Each test below starts from a streak a first serve process reported (three failing passes, the
# report delivered, the process stopped), so the state is the one serve itself wrote. The copy in
# the state lags what the process knows whenever a save met a busy lock; these are the ways that
# lag could carry a mark from one streak into another.


def _kind(message: Message) -> str:
    if "failed in a row" in message.subject:
        return "report"
    if message.subject.endswith("passes complete again"):
        return "recovery"
    return "other"


def _kinds(notifier: SpyNotifier) -> list[str]:
    return [_kind(message) for message in notifier.sent]


def _reported_streak(rig: Rig) -> None:
    """A first serve process: three failing passes, the report delivered and marked, then stopped."""
    first = SpyNotifier("ntfy")
    rig.loop(first, open_site=_failing_first(rig, 3, error="down")).run(ClockedStop(rig.clock, waits=2))
    assert _kinds(first) == ["report"]


def _scripted(rig: Rig, *, fails: set[int], busy: list[bool]) -> Callable[[], AbstractContextManager[SiteAccess]]:
    """Pass n (counted from 1) raises when n is in ``fails``; every pass starts with the lock free."""
    opener = site_opener(transport=rig.site.transport(), clock=rig.clock)
    opened: list[int] = []

    def open_site() -> AbstractContextManager[SiteAccess]:
        opened.append(len(opened) + 1)
        busy[0] = False
        if opened[-1] in fails:
            raise RuntimeError("down")
        return opener(rig.settings)

    return open_site


def _busy_for_the_first_recovery_record(busy: list[bool]) -> Callable[[Message], None]:
    """Once the first recovery was sent, the lock is held elsewhere: its record is not saved."""
    sent: list[str] = []

    def on_send(message: Message) -> None:
        if _kind(message) == "recovery" and "recovery" not in sent:
            busy[0] = True
        sent.append(_kind(message))

    return on_send


def _refuse_the_first_recovery(ntfy: SpyNotifier) -> Callable[[Message], None]:
    def answer(message: Message) -> None:
        recoveries = [sent for sent in ntfy.sent if _kind(sent) == "recovery"]
        ntfy.fails_with = "refused" if _kind(message) == "recovery" and len(recoveries) == 1 else None

    return answer


def _recorded(caplog: pytest.LogCaptureFixture) -> list[bool | None]:
    return [record.__dict__["pass_delivery_recorded"] for record in caplog.records if record.name == PASS_LOGGER]


def test_a_recovery_delivered_while_the_lock_was_busy_does_not_silence_the_next_streak(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The re-review's interleaving. The first pass completes and its recovery is delivered, but its
    # record meets a busy lock, so the state still holds the reported streak. Passes 2 to 4 fail: a
    # NEW streak, whose report must go out; pass 5 completes and carries its one recovery.
    rig = _rig(home_site, tmp_path)
    _reported_streak(rig)
    caplog.clear()
    busy = [False]
    ntfy = SpyNotifier("ntfy", on_send=_busy_for_the_first_recovery_record(busy))
    open_site = _scripted(rig, fails={2, 3, 4}, busy=busy)
    loop = rig.loop(ntfy, lock=_busy_lock(rig, busy), lock_wait_s=0.5, open_site=open_site)
    loop.run(ClockedStop(rig.clock, waits=4))
    assert _recorded(caplog) == [False, True]  # the interleaving ran: pass 1's record was not saved
    assert _kinds(ntfy) == ["recovery", "report", "recovery"]
    assert ntfy.sent[1].subject == "[home] soundtouch-watchdog: 3 passes failed in a row"
    assert ntfy.sent[2].body.startswith("Passes complete again, after 3 failed in a row.")
    assert rig.state().failing_passes.consecutive == 0


def test_a_recovery_delivered_while_the_lock_was_busy_is_not_sent_again_by_the_next_completed_pass(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The state still holds the reported streak after the recovery's record met a busy lock; the
    # process knows the recovery went out, so no later pass sends it again, and the next record
    # brings the state up to date: a restart owes nothing either.
    rig = _rig(home_site, tmp_path)
    _reported_streak(rig)
    caplog.clear()
    busy = [False]
    ntfy = SpyNotifier("ntfy", on_send=_busy_for_the_first_recovery_record(busy))
    open_site = _scripted(rig, fails=set(), busy=busy)
    rig.loop(ntfy, lock=_busy_lock(rig, busy), lock_wait_s=0.5, open_site=open_site).run(
        ClockedStop(rig.clock, waits=2)
    )
    assert _recorded(caplog)[0] is False
    assert _kinds(ntfy).count("recovery") == 1
    restarted = SpyNotifier("ntfy")
    rig.loop(restarted).run(ClockedStop(rig.clock, waits=0))
    assert "recovery" not in _kinds(restarted)
    assert rig.state().failing_passes.consecutive == 0


def test_a_recovery_delivered_while_the_lock_was_busy_is_not_sent_again_after_one_failing_pass(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # As above, with one failing pass between: its count is saved over the stale reported streak,
    # which must not bring that mark back, so the completed pass after it owes nothing.
    rig = _rig(home_site, tmp_path)
    _reported_streak(rig)
    caplog.clear()
    busy = [False]
    ntfy = SpyNotifier("ntfy", on_send=_busy_for_the_first_recovery_record(busy))
    open_site = _scripted(rig, fails={2}, busy=busy)
    rig.loop(ntfy, lock=_busy_lock(rig, busy), lock_wait_s=0.5, open_site=open_site).run(
        ClockedStop(rig.clock, waits=3)
    )
    assert _recorded(caplog)[0] is False
    assert all(record.__dict__["pass_failing_persisted"] for record in _failures(caplog))
    assert _kinds(ntfy).count("recovery") == 1
    assert "report" not in _kinds(ntfy)


def test_a_restart_after_an_unrecorded_recovery_does_not_silence_the_next_streak(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # A streak is reported, its recovery delivered with the record meeting a busy lock, and the
    # process stops: the state still says the streak runs and was reported. The completed pass
    # saved its own last_pass_at, so the restarted process knows that streak ended: three new
    # failures are a new streak with a report of its own.
    rig = _rig(home_site, tmp_path)
    busy = [False]
    first = SpyNotifier("ntfy", on_send=_busy_for_the_first_recovery_record(busy))
    open_site = _scripted(rig, fails={1, 2, 3}, busy=busy)
    rig.loop(first, lock=_busy_lock(rig, busy), lock_wait_s=0.5, open_site=open_site).run(
        ClockedStop(rig.clock, waits=3)
    )
    assert _kinds(first) == ["report", "recovery"]
    assert rig.state().failing_passes.consecutive == 3  # the record never ran: the state lags
    second = SpyNotifier("ntfy")
    rig.loop(second, open_site=_scripted(rig, fails={1, 2, 3}, busy=[False])).run(ClockedStop(rig.clock, waits=3))
    assert _kinds(second) == ["report", "recovery"]
    assert second.sent[0].subject == "[home] soundtouch-watchdog: 3 passes failed in a row"


def test_a_new_streak_after_an_undelivered_recovery_gets_its_own_report(home_site: FakeSite, tmp_path: Path) -> None:
    # The recovery of the stored streak is refused, so it stays owed. Three failures after it are a
    # new streak: an owed recovery is a mark of the streak before, never a reason to keep this one
    # quiet. One recovery then covers both.
    rig = _rig(home_site, tmp_path)
    _reported_streak(rig)
    ntfy = SpyNotifier("ntfy")
    ntfy.on_send = _refuse_the_first_recovery(ntfy)
    rig.loop(ntfy, open_site=_scripted(rig, fails={2, 3, 4}, busy=[False])).run(ClockedStop(rig.clock, waits=4))
    assert _kinds(ntfy) == ["recovery", "report", "recovery"]
    restarted = SpyNotifier("ntfy")
    rig.loop(restarted).run(ClockedStop(rig.clock, waits=0))
    assert "recovery" not in _kinds(restarted)


def test_a_recovery_owed_from_before_an_unreadable_start_survives_its_refusal_and_a_failure(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The start cannot read the state. The first pass reads the stored mark and carries the
    # recovery, which is refused; a failing pass follows. The recovery is still owed, so the next
    # completed pass sends it. (A rule that trusts the stored mark only while the stored streak is
    # unknown loses it here: the first pass ends the unknown window without adopting the mark.)
    rig = _rig(home_site, tmp_path)
    _reported_streak(rig)
    busy = [True]  # the start finds the lock held; each pass starts with it free
    ntfy = SpyNotifier("ntfy")
    ntfy.on_send = _refuse_the_first_recovery(ntfy)
    open_site = _scripted(rig, fails={2}, busy=busy)
    rig.loop(ntfy, lock=_busy_lock(rig, busy), lock_wait_s=0.5, open_site=open_site).run(
        ClockedStop(rig.clock, waits=2)
    )
    assert _kinds(ntfy) == ["recovery", "recovery"]
    restarted = SpyNotifier("ntfy")
    rig.loop(restarted).run(ClockedStop(rig.clock, waits=0))
    assert "recovery" not in _kinds(restarted)
    assert rig.state().failing_passes.consecutive == 0


class _FullDisk:
    """The real store, whose saves fail once ``full`` is set, as on a full disk (a StateStore)."""

    def __init__(self, store: FileStateStore) -> None:
        self.store = store
        self.full = False

    @property
    def path(self) -> Path:
        return self.store.path

    def lock(
        self, *, timeout_s: float | None = None, on_wait: Callable[[Path], None] | None = None
    ) -> AbstractContextManager[None]:
        return self.store.lock(timeout_s=timeout_s, on_wait=on_wait)

    def load(self) -> StoredState:
        return self.store.load()

    def save(self, state: StoredState) -> None:
        if self.full:
            raise OSError(errno.ENOSPC, "No space left on device")
        self.store.save(state)

    def snapshot(self) -> StoredState:
        return self.store.snapshot()

    def check_path(self) -> None:
        self.store.check_path()


def test_a_pass_that_delivered_and_then_failed_sends_its_report_inside_the_same_extension(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Two failures are stored. The third pass delivers its message (the deadline grows by the
    # notifiers' 70 s first), then its record fails on a full disk, and the failing count cannot
    # be saved either: the report goes out in the same pass, inside what that extension left,
    # never with a second 70 s on top.
    rig = _rig(home_site, tmp_path, max_parallel=16)
    rig.save(lambda s: replace(s, failing_passes=FailingPasses(consecutive=2, since=NOW - 1200)))
    disk = _FullDisk(rig.store)
    armed_at: dict[str, str] = {}

    def on_send(message: Message) -> None:
        starts = [event for event in rig.timers.events if event.startswith("timer start")]
        armed_at["report" if "failed in a row" in message.subject else "pass"] = starts[-1]
        disk.full = True

    rig.loop(SpyNotifier("ntfy", on_send=on_send, budget_s=70), store=disk).run(ClockedStop(rig.clock, waits=0))
    assert armed_at == {"pass": "timer start 370", "report": "timer start 370"}
    assert rig.timers.running == 0


def _armed_at_send(rig: Rig, armed: dict[str, int]) -> Callable[[Message], None]:
    """Record, per message (a report by its kind, any other by its subject), the timers running at its send."""

    def record(message: Message) -> None:
        kind = _kind(message)
        armed[message.subject if kind == "other" else kind] = rig.timers.running

    return record


def test_a_report_after_passes_the_busy_lock_skipped_is_sent_under_the_deadline(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The first pass completes; from the second on the lock stays held past its bound, so no pass
    # ever holds it and nothing re-arms the deadline. The report is working time all the same: a
    # hung name lookup inside it must still end at exit 70, not hang serve.
    rig = _rig(home_site, tmp_path)
    busy = [False]
    armed: dict[str, int] = {}
    rig.loop(SpyNotifier("ntfy", on_send=_armed_at_send(rig, armed)), lock=_busy_lock(rig, busy)).run(
        _BusyFromTheFirstWait(ClockedStop(rig.clock, waits=3), busy)
    )
    assert armed["report"] == 1
    assert rig.timers.running == 0


def test_a_start_message_after_a_busy_start_read_is_sent_under_the_deadline(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _started_rig(home_site, tmp_path)
    attempts: list[float | None] = []

    @contextmanager
    def busy_at_start(*, timeout_s: float | None) -> Generator[None]:
        attempts.append(timeout_s)
        if len(attempts) == 1:
            raise StateLockTimeoutError(rig.store.lock_path, timeout_s=timeout_s or 0)
        with rig.store.lock(timeout_s=timeout_s):
            yield

    armed: dict[str, int] = {}
    rig.loop(SpyNotifier("ntfy", on_send=_armed_at_send(rig, armed)), lock=busy_at_start, lock_wait_s=0.5).run(
        ClockedStop(rig.clock, waits=0)
    )
    assert armed["[home] soundtouch-watchdog: started"] == 1
    assert rig.timers.running == 0


def test_a_report_after_the_failing_count_could_not_be_saved_is_sent_under_the_deadline(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Every pass fails before it holds the lock, and the lock is busy for the failing count's
    # save: that wait gave up, so only the report itself can arm the deadline.
    rig = _rig(home_site, tmp_path)
    busy = [False]
    armed: dict[str, int] = {}
    rig.loop(
        SpyNotifier("ntfy", on_send=_armed_at_send(rig, armed)),
        lock=_busy_lock(rig, busy),
        lock_wait_s=0.5,
        open_site=_failing_first(rig, 99, error="down"),
    ).run(_BusyFromTheFirstWait(ClockedStop(rig.clock, waits=2), busy))
    assert armed["report"] == 1
    assert rig.timers.running == 0


def test_every_heartbeat_is_sent_under_the_deadline(home_site: FakeSite, tmp_path: Path) -> None:
    # The ping is working time like a delivery: it is armed by the ping itself, whatever lock
    # wait came before it.
    rig = _rig(home_site, tmp_path)
    running: list[int] = []
    heartbeat = SpyHeartbeat(on_beat=lambda: running.append(rig.timers.running))
    rig.loop(SpyNotifier("ntfy"), heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=1))
    assert running
    assert all(count == 1 for count in running)


def test_the_failing_pass_error_line_carries_a_redacted_traceback_and_no_raw_exception(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    error = f"could not reach https://hc.example/ping/{TOKEN}"
    rig.loop(SpyNotifier("ntfy"), open_site=_failing_first(rig, 1, error=error)).run(ClockedStop(rig.clock, waits=0))
    (record,) = _failures(caplog)
    assert TOKEN not in logging.Formatter().format(record)
    assert TOKEN not in record.getMessage()
    assert TOKEN not in str(record.args)
    assert (record.exc_info, record.exc_text, record.stack_info) == (None, None, None)
    # The traceback is still there for whoever debugs it, with every URL cut to its host.
    traceback_text = record.__dict__["pass_traceback"]
    assert traceback_text.startswith("Traceback (most recent call last):")
    assert "in open_site" in traceback_text
    assert traceback_text.rstrip().endswith("RuntimeError: could not reach https://hc.example/...")
    assert not any(TOKEN in text for text in _texts(caplog))


_DEFAULT_LOGGING_TOML = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "soundtouch_watchdog"
    / "adapters"
    / "config"
    / "defaultconfig.d"
    / "90-logging.toml"
)


def test_the_failing_pass_error_reaches_the_structured_log_without_the_token(
    home_site: FakeSite, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    # Through the shipped [lib_log_rich] table, as serve logs in production: its stdlib handler
    # forwards exc_info, so a raw exception on the record would reach every structured backend.
    init_logging(
        Config({"lib_log_rich": tomllib.loads(_DEFAULT_LOGGING_TOML.read_text(encoding="utf-8"))["lib_log_rich"]}, {})
    )
    rig = _rig(home_site, tmp_path)
    error = f"could not reach https://hc.example/ping/{TOKEN}"
    rig.loop(SpyNotifier("ntfy"), open_site=_failing_first(rig, 1, error=error)).run(ClockedStop(rig.clock, waits=0))
    dumped = lib_log_rich.runtime.dump(dump_format="json")
    assert "pass failed (1 in a row)" in dumped, "control: the dump must show the failing-pass line"
    assert "https://hc.example/..." in dumped
    assert TOKEN not in dumped
    # The shipped table also writes the line to the console. capfd takes it, so a run without
    # capture (pytest -s) shows no stray ERROR line, and the console copy is held to the same rule.
    lib_log_rich.runtime.flush()
    console = capfd.readouterr().err
    assert "station pass failed (1 in a row)" in console, "control: the console must show the failing-pass line"
    assert "https://hc.example/..." in console
    assert TOKEN not in console


# --- the dead-man heartbeat (plan decision 8) ---------------------------------------------------


def test_a_heartbeat_follows_every_delivered_pass_one_broken_notifier_of_two_included(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    heartbeat = SpyHeartbeat()
    rig.loop(SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy"), heartbeat=heartbeat).run(
        ClockedStop(rig.clock, waits=1)
    )
    # The first pass's summary reached ntfy; the second pass had nothing due, which counts as delivered.
    assert heartbeat.beats == 2
    lines = [r for r in caplog.records if r.name == PASS_LOGGER]
    assert [line.__dict__["pass_heartbeat_sent"] for line in lines] == [True, True]


def test_no_heartbeat_follows_a_message_no_notifier_took(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    heartbeat = SpyHeartbeat()
    rig.loop(SpyNotifier("ntfy", fails_with="refused"), heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=1))
    assert heartbeat.beats == 0


def test_no_heartbeat_follows_a_delivery_that_was_not_recorded(home_site: FakeSite, tmp_path: Path) -> None:
    # Every speaker and every stream in one wave, so the re-lock's bound stays the 0.2 s given.
    rig = _rig(home_site, tmp_path, max_parallel=16)
    release, hold = _held_elsewhere(rig.store)
    heartbeat = SpyHeartbeat()
    loop = rig.loop(SpyNotifier("ntfy", on_send=lambda _m: hold()), lock_wait_s=0.2, heartbeat=heartbeat)
    try:
        worker = _run_in_thread(loop, ClockedStop(rig.clock, waits=0))
        hung = worker.is_alive()
    finally:
        release.set()
    assert not hung
    assert heartbeat.beats == 0


def test_no_heartbeat_follows_a_failing_pass(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    heartbeat = SpyHeartbeat()
    rig.loop(SpyNotifier("ntfy"), open_site=_failing_first(rig, 99, error="down"), heartbeat=heartbeat).run(
        ClockedStop(rig.clock, waits=1)
    )
    assert heartbeat.beats == 0


def test_the_deadline_grows_by_the_heartbeat_budget_before_the_get(home_site: FakeSite, tmp_path: Path) -> None:
    # One wave: the deadline is the base 300; the record resumes it, and the GET gets 10 s more.
    rig = _rig(home_site, tmp_path, max_parallel=16)
    at_beat: list[list[str]] = []
    heartbeat = SpyHeartbeat(budget_s=10, on_beat=lambda: at_beat.append(list(rig.timers.events)))
    rig.loop(SpyNotifier("ntfy"), heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=0))
    ((*_, before, rearmed),) = at_beat
    assert (before, rearmed) == ("timer cancel", "timer start 310")
    assert rig.timers.running == 0


def test_a_failed_heartbeat_is_a_warning_and_the_pass_still_completes(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    heartbeat = SpyHeartbeat(fails_with="the heartbeat URL answered HTTP 500")
    loop = rig.loop(SpyNotifier("ntfy"), heartbeat=heartbeat)
    loop.run(ClockedStop(rig.clock, waits=1))
    assert heartbeat.beats == 2
    warnings = [r for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == ["heartbeat not sent: the heartbeat URL answered HTTP 500"] * 2
    assert _failures(caplog) == []
    assert loop.failing_passes == FailingPasses()


def test_a_heartbeat_that_raises_does_not_fail_the_pass_and_is_named_by_its_type_alone(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)

    def broken() -> None:
        raise RuntimeError(f"https://hc.example/ping/{TOKEN}")

    loop = rig.loop(SpyNotifier("ntfy"), heartbeat=SpyHeartbeat(on_beat=broken))
    loop.run(ClockedStop(rig.clock, waits=0))
    assert _failures(caplog) == []
    assert not any(TOKEN in text for text in _texts(caplog))
    assert "heartbeat not sent: the heartbeat raised RuntimeError" in [r.getMessage() for r in caplog.records]


@pytest.mark.parametrize("answer", ["500", "no server"])
def test_the_heartbeat_url_reaches_no_log_line_and_no_message_on_any_path(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, httpserver: HTTPServer, answer: str
) -> None:
    if answer == "500":
        httpserver.expect_request(f"/ping/{TOKEN}").respond_with_data(TOKEN, status=500)
        url = httpserver.url_for(f"/ping/{TOKEN}")
    else:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{probe.getsockname()[1]}/ping/{TOKEN}"
    rig = _started_rig(home_site, tmp_path)
    settings = HeartbeatSettings(secret_url=SecretStr(url), timeout_s=5)
    ntfy = SpyNotifier("ntfy")
    with caplog.at_level(logging.DEBUG):
        rig.loop(ntfy, heartbeat=HttpHeartbeat(settings)).run(ClockedStop(rig.clock, waits=1))
    beats = [r for r in caplog.records if r.getMessage().startswith("heartbeat not sent:")]
    assert len(beats) == 2
    assert not any(TOKEN in text for text in _texts(caplog))
    assert all(TOKEN not in message.subject + message.body for message in ntfy.sent)


@pytest.mark.parametrize(("url", "beats"), [("", 0), ("https://hc.example/ping/x", 1)], ids=["no-url", "a-url"])
def test_serve_pings_only_when_a_heartbeat_url_is_set(
    home_site: FakeSite, tmp_path: Path, url: str, beats: int
) -> None:
    settings = _settings(tmp_path).model_copy(update={"heartbeat": HeartbeatSettings(secret_url=SecretStr(url))})
    heartbeat = SpyHeartbeat()
    services = build_testing(site=home_site, now=NOW, doubles=ServeDoubles(heartbeat=heartbeat))
    services.serve_loop(settings, notifiers=(SpyNotifier("ntfy"),)).run(ClockedStop(FakeClock(NOW), waits=0))
    assert heartbeat.beats == beats


# --- the first-pass summary through serve (Task 14's choices) -----------------------------------


def test_a_first_pass_with_the_service_down_defers_the_summary_to_the_first_pass_it_answers_on(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path)
    home_site.service_up = False
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    # Nothing sent: service-down is one pass old, and no last-known-good could be taken.
    assert ntfy.sent == []
    state = rig.state()
    assert state.watch.baselines == {}
    assert not state.first_pass_summary.due
    home_site.service_up = True
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    (summary,) = ntfy.sent
    assert "Last-known-good taken so far:" in summary.body
    assert rig.state().first_pass_summary.delivered


def test_a_service_that_lists_no_speakers_alerts_even_with_the_start_message_off(tmp_path: Path) -> None:
    # The owner's only sign of a wrong service_url (or speakers never redirected) must not be a
    # start message: with it off, and the heartbeat green, nothing else would ever be sent.
    rig = _rig(FakeSite(), tmp_path)
    ntfy = SpyNotifier("ntfy")
    heartbeat = SpyHeartbeat()
    rig.loop(ntfy, heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=20))
    subjects = [message.subject for message in ntfy.sent]
    assert subjects == ["[home] soundtouch-watchdog: 1 alert"]
    assert "no-speakers" in ntfy.sent[0].body
    assert heartbeat.beats == 21


def test_a_failing_report_off_for_email_reaches_ntfy_and_so_does_its_recovery(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages({"failing_passes": False}))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, open_site=_failing_first(rig, 3, error="down")).run(ClockedStop(rig.clock, waits=3))
    # email keeps passes_complete_again on, but carries no report, so no "complete again" either.
    assert _kinds(email) == ["other"]
    assert _kinds(ntfy) == ["report", "recovery"]


def test_a_failing_report_no_notifier_carries_is_not_marked_and_owes_no_recovery(
    home_site: FakeSite, tmp_path: Path
) -> None:
    off: dict[str, object] = {"failing_passes": False}
    rig = _rig(home_site, tmp_path, messages=_messages(off, off))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, open_site=_failing_first(rig, 3, error="down")).run(ClockedStop(rig.clock, waits=3))
    assert _kinds(email) == ["other"] == _kinds(ntfy)
    assert rig.state().failing_passes == FailingPasses()


def test_a_failing_report_no_notifier_carries_leaves_the_streak_unmarked(home_site: FakeSite, tmp_path: Path) -> None:
    off: dict[str, object] = {"failing_passes": False}
    rig = _rig(home_site, tmp_path, messages=_messages(off, off))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    loop = rig.loop(email, ntfy, open_site=_failing_first(rig, 9, error="down"))
    loop.run(ClockedStop(rig.clock, waits=3))
    # The streak reached the report's threshold, yet nothing was sent and nothing marked.
    assert email.sent == [] == ntfy.sent
    assert loop.failing_passes.consecutive >= 3
    assert loop.failing_passes.reported is None
    assert rig.state().failing_passes.reported is None


# --- the hourly floor: a notifier is sent at most one message an hour, whatever loops -----------

HOUR_S = 3600
#: Three hours of site passes, ten minutes apart.
THREE_HOURS_OF_WAITS = 3 * HOUR_S // SITE_S
SHORT_PRESETS = (Path(__file__).parent / "fixtures" / "speaker" / "presets_five.xml").read_bytes()


class _FlipOnEveryWait:
    """A :class:`ClockedStop` that also flips the site after every wait it resumes from."""

    def __init__(self, stop: ClockedStop, flip: Callable[[], None]) -> None:
        self._stop = stop
        self._flip = flip

    def is_set(self) -> bool:
        return self._stop.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        stopped = self._stop.wait(timeout)
        if not stopped:
            self._flip()
        return stopped


def _timed(name: str, rig: Rig) -> tuple[SpyNotifier, list[int]]:
    """A spy notifier, and the seconds after NOW at which it was given each message."""
    times: list[int] = []
    return SpyNotifier(name, on_send=lambda _message: times.append(rig.clock.now() - NOW)), times


def _most_in_one_hour(times: list[int]) -> int:
    """The most messages that fall inside any window of one hour."""
    return max((sum(1 for t in times if start <= t < start + HOUR_S) for start in times), default=0)


def _flapping_speaker(site: FakeSite) -> Callable[[], None]:
    """Flip speaker 1 between its full presets and a set missing one, on every call."""
    speaker = site.speakers["192.0.2.11"]
    full = speaker.presets

    def flip() -> None:
        speaker.presets = full if speaker.presets == SHORT_PRESETS else SHORT_PRESETS

    return flip


def test_a_speaker_flapping_every_pass_for_three_hours_is_mailed_at_most_once_an_hour(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, messages=_messages(NO_SUMMARY))
    email, times = _timed("email", rig)
    stop = _FlipOnEveryWait(ClockedStop(rig.clock, waits=THREE_HOURS_OF_WAITS), _flapping_speaker(home_site))
    rig.loop(email).run(stop)
    assert email.sent, "the flapping speaker was never reported"
    assert _most_in_one_hour(times) == 1, times
    # Nothing is lost: the last message says the speaker is fine again.
    assert "fine again" in email.sent[-1].body


def test_passes_that_keep_failing_and_completing_are_mailed_at_most_once_an_hour(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, messages=_messages(NO_SUMMARY))
    email, times = _timed("email", rig)
    # Three passes fail, the fourth completes, for three hours: a report and a recovery each round.
    fails = {n for n in range(1, THREE_HOURS_OF_WAITS + 2) if n % 4 != 0}
    rig.loop(email, open_site=_scripted(rig, fails=fails, busy=[False])).run(
        ClockedStop(rig.clock, waits=THREE_HOURS_OF_WAITS)
    )
    assert email.sent, "the failing passes were never reported"
    assert _most_in_one_hour(times) == 1, times
    # Each report the floor held is named in a later message.
    assert any("passes failed in a row" in m.body for m in email.sent[1:])


def test_a_serve_restarted_every_ten_minutes_mails_its_start_at_most_once_an_hour(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, messages=_messages({"start": True, **NO_SUMMARY}))
    email, times = _timed("email", rig)
    for _restart in range(THREE_HOURS_OF_WAITS):
        # Each process runs one pass and is stopped; the next starts ten minutes later.
        rig.loop(email).run(ClockedStop(rig.clock, waits=0))
        rig.clock.advance(SITE_S)
    assert email.sent, "no start was ever reported"
    assert _most_in_one_hour(times) == 1, times
    # Every start in between is named in the next start message, not lost.
    assert times[:2] == [0, HOUR_S]
    assert email.sent[1].subject == "[home] soundtouch-watchdog: started; 5 messages held back"
    assert email.sent[1].body.count("  started") == 5


def test_an_alert_the_floor_held_is_sent_with_its_recovery_once_the_floor_opens(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, service_down=1, messages=_messages(NO_SUMMARY))
    # email took a message a moment ago, so its floor is shut for the next hour.
    rig.save(lambda s: replace(s, message_floors={"email": MessageFloor(last_sent_at=NOW)}))
    home_site.service_up = False
    email, times = _timed("email", rig)
    # Down for the first pass only: the alert falls due under the shut floor, and the fault clears.
    stop = _FlipOnEveryWait(ClockedStop(rig.clock, waits=7), lambda: _service_up(home_site))
    rig.loop(email).run(stop)
    assert times == [HOUR_S]
    told = email.sent[0]
    assert told.urgent
    assert "service-down" in told.body
    assert "fine again" in told.body
    assert _not_alerted(rig)


def test_a_start_the_floor_held_is_named_in_the_next_message(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, messages=_messages({"start": True, **NO_SUMMARY}))
    email, times = _timed("email", rig)
    rig.loop(email).run(ClockedStop(rig.clock, waits=0))
    rig.clock.advance(SITE_S)
    # Restarted ten minutes later: that start is held, and nothing else becomes due.
    rig.loop(email).run(ClockedStop(rig.clock, waits=6))
    assert times == [0, HOUR_S]
    note = email.sent[1]
    assert note.subject == "[home] soundtouch-watchdog: 1 message held back"
    assert "started" in note.body
    assert "None of it is still open." in note.body
    # The note went out on its own once the start floor opened: it counts against that floor only.
    state = rig.state()
    assert "email" not in state.message_floors
    assert state.start_floors["email"] == MessageFloor(last_sent_at=NOW + HOUR_S)


def test_a_held_message_does_not_stop_the_heartbeat(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, service_down=1, messages=_messages(NO_SUMMARY))
    rig.save(lambda s: replace(s, message_floors={"email": MessageFloor(last_sent_at=NOW)}))
    home_site.service_up = False
    heartbeat = SpyHeartbeat()
    rig.loop(SpyNotifier("email"), heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=2))
    # Held, not failed: every pass completed and nothing that was sent went missing.
    assert heartbeat.beats == 3


# --- the start message keeps a floor of its own ---------------------------------------------------

_WITH_START = {"start": True, **NO_SUMMARY}


def _service_down(site: FakeSite) -> None:
    site.service_up = False


def test_an_alert_due_ten_minutes_after_a_start_is_mailed_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, service_down=1, messages=_messages(_WITH_START))
    email, times = _timed("email", rig)
    # Up for the first pass, down from the second: the alert falls due ten minutes after the start.
    stop = _FlipOnEveryWait(ClockedStop(rig.clock, waits=1), lambda: _service_down(home_site))
    rig.loop(email).run(stop)
    assert times == [0, SITE_S]
    start, alert = email.sent
    assert start.subject == "[home] soundtouch-watchdog: started"
    assert "service-down" in alert.body
    state = rig.state()
    assert state.start_floors["email"] == MessageFloor(last_sent_at=NOW)
    assert state.message_floors["email"] == MessageFloor(last_sent_at=NOW + SITE_S)


def test_a_second_start_within_the_hour_is_held_and_named_in_the_next_alert(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, service_down=1, messages=_messages(_WITH_START))
    email, times = _timed("email", rig)
    rig.loop(email).run(ClockedStop(rig.clock, waits=0))
    rig.clock.advance(HOUR_S // 2)
    # Restarted half an hour later: that start is held; the alert ten minutes on goes out with its name.
    stop = _FlipOnEveryWait(ClockedStop(rig.clock, waits=1), lambda: _service_down(home_site))
    rig.loop(email).run(stop)
    assert times == [0, HOUR_S // 2 + SITE_S]
    alert = email.sent[1]
    assert alert.subject.endswith("; 1 message held back")
    assert "service-down" in alert.body
    assert "  started" in alert.body
    # Named, so no longer held; the start floor still runs from the first start.
    state = rig.state()
    assert state.start_floors["email"] == MessageFloor(last_sent_at=NOW)
    assert state.message_floors["email"] == MessageFloor(last_sent_at=NOW + HOUR_S // 2 + SITE_S)


def test_a_serve_restarted_every_minute_for_an_hour_mails_one_start(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, messages=_messages(_WITH_START))
    email, times = _timed("email", rig)
    for _restart in range(HOUR_S // 60):
        rig.loop(email).run(ClockedStop(rig.clock, waits=0))
        rig.clock.advance(60)
    assert times == [0]
    assert email.sent[0].subject == "[home] soundtouch-watchdog: started"
    held = rig.state().start_floors["email"]
    assert (held.last_sent_at, held.held_count) == (NOW, HOUR_S // 60 - 1)


def test_the_loop_sends_in_the_language_that_is_set_and_keeps_its_own_words_english(
    home_site: FakeSite, tmp_path: Path
) -> None:
    german = _messages(_WITH_START).model_copy(update={"language": Language.DE})
    rig = _rig(home_site, tmp_path, floor_s=None, messages=german)
    email = SpyNotifier("email")
    rig.loop(email).run(ClockedStop(rig.clock, waits=0))
    assert email.sent[0].subject == "[home] soundtouch-watchdog: gestartet"


def test_a_failing_report_and_its_recovery_leave_in_the_language_too(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages(_WITH_START).model_copy(update={"language": Language.DE}))
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy, open_site=_failing_first(rig, 3, error="disk full")).run(ClockedStop(rig.clock, waits=3))
    assert [m.subject for m in ntfy.sent] == [
        "[home] soundtouch-watchdog: 3 Durchgänge in Folge gescheitert",
        "[home] soundtouch-watchdog: überwacht: 2 Lautsprecher; die Durchgänge laufen wieder",
    ]


def test_the_loop_has_one_way_out() -> None:
    # A second one could leave the language behind.
    calls = [node.func for node in ast.walk(ast.parse(inspect.getsource(serve_module))) if isinstance(node, ast.Call)]
    names = [call.attr if isinstance(call, ast.Attribute) else getattr(call, "id", "") for call in calls]
    assert (names.count("deliver_each"), names.count("send")) == (1, 0)


def _corrupt(rig: Rig) -> CorruptNotice:
    return CorruptNotice(moved_to=rig.store.path.with_name("state.json.corrupt-100"), found_at=100)


def test_a_corrupt_notice_alone_at_start_goes_out_at_once_after_an_alert_minutes_before(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Start off, corrupt_state on: the start path carries the corrupt notice alone.
    rig = _rig(home_site, tmp_path, floor_s=None, messages=_messages(NO_SUMMARY))
    notice = _corrupt(rig)
    floors = {"email": MessageFloor(last_sent_at=NOW - SITE_S)}
    rig.save(lambda s: replace(s, corrupt_notice=notice, message_floors=floors))
    email, times = _timed("email", rig)
    rig.loop(email).run(ClockedStop(rig.clock, waits=0))
    assert times == [0]
    assert email.sent[0].subject == "[home] soundtouch-watchdog: the state file was corrupt"
    state = rig.state()
    assert state.corrupt_notice is None
    # A start-path message: it moved the start floor, and the alert's floor runs on untouched.
    assert state.message_floors["email"] == MessageFloor(last_sent_at=NOW - SITE_S)
    assert state.start_floors["email"] == MessageFloor(last_sent_at=NOW)


def test_a_corrupt_notice_the_start_floor_holds_rides_on_the_first_pass_message(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, floor_s=None, messages=_messages(NO_SUMMARY))
    notice = _corrupt(rig)
    floors = {"email": MessageFloor(last_sent_at=NOW - SITE_S)}
    rig.save(lambda s: replace(s, corrupt_notice=notice, start_floors=floors))
    email, times = _timed("email", rig)
    rig.loop(email).run(ClockedStop(rig.clock, waits=0))
    # The start floor held the start's notice; it stayed owed, and the first pass carried it at once.
    assert times == [0]
    told = email.sent[0]
    assert "state.json.corrupt-100" in told.body
    assert told.subject.endswith("; 1 message held back")
    state = rig.state()
    assert state.corrupt_notice is None
    assert state.start_floors["email"] == MessageFloor(last_sent_at=NOW - SITE_S)
    assert state.message_floors["email"] == MessageFloor(last_sent_at=NOW)


def test_serve_started_warns_of_a_budget_a_clock_pass_leaves_short_for_the_dry_run(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The home site's three keys: the clock repair live, the account repair dry, 150 s between them.
    rig = _rig(home_site, tmp_path)
    repair = rig.settings.repair.model_copy(
        update={"enabled": True, "dry_run": False, "kinds": (FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET)}
    )
    rig.settings = rig.settings.model_copy(update={"repair": repair})
    rig.loop(SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "re-read" in r.getMessage()]
    assert warned == [repair_warnings(rig.settings)[0]]
    assert "at least 340 covers it" in warned[0]
