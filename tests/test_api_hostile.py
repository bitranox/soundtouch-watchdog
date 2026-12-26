"""Callers that hang, flood or go away cost the watching nothing: no pass, no time, no thread."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

import pytest
from message_levels import every_message

from soundtouch_watchdog.adapters.config.api_settings import ApiSettings
from soundtouch_watchdog.adapters.config.watchdog import AlertSettings, Intervals, StateSettings, WatchdogSettings
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock
from soundtouch_watchdog.composition import build_testing

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.serve import ServeLoop

NOW = 1_790_519_120
PLACES = 4
PASSES = 40
STATUS = b'{"version": 1, "command": "status"}\n'


@pytest.fixture
def run() -> Iterator[Path]:
    # tmp_path is too long for a socket's address on some hosts.
    with TemporaryDirectory(prefix="stw-") as directory:
        yield Path(directory)


def _loop(site: FakeSite, *, state: Path, run: Path, timeout_s: int) -> ServeLoop:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=600, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=0),
        messages=every_message(),
        state=StateSettings(directory=str(state)),
        api=ApiSettings(max_connections=PLACES, request_timeout_s=timeout_s),
    )
    services = build_testing(site=site, now=NOW, doubles=ServeDoubles(runtime_directory=str(run)))
    return services.serve_loop(settings, notifiers=(SpyNotifier("ntfy"),))


class _Attacked(ClockedStop):
    """Starts the attack when the socket is first there, and counts the passes that follow."""

    def __init__(self, path: Path, attack: Callable[[], object], *, waits: int = PASSES) -> None:
        super().__init__(FakeClock(NOW), waits=waits)
        self._path = path
        self._attack: Callable[[], object] | None = attack

    def is_set(self) -> bool:
        if self._attack is not None and self._path.exists():
            attack, self._attack = self._attack, None
            attack()
        return super().is_set()


def _connect(path: Path) -> socket.socket:
    caller = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    caller.settimeout(10)
    caller.connect(str(path))
    return caller


def _answer(caller: socket.socket) -> dict[str, Any]:
    # One line, not up to the end: a caller turned away can be reset right behind its answer.
    with caller.makefile("rb") as told:
        return json.loads(told.readline())


def _callers() -> int:
    return sum(thread.name in {"api", "api-caller"} for thread in threading.enumerate())


def test_every_place_held_by_a_silent_caller_delays_no_pass(home_site: FakeSite, tmp_path: Path, run: Path) -> None:
    path = run / "api.sock"
    quiet = ClockedStop(FakeClock(NOW), waits=PASSES)
    _loop(home_site, state=tmp_path / "quiet", run=run, timeout_s=60).run(quiet)
    held: list[socket.socket] = []

    def hold_all() -> None:
        held.extend(_connect(path) for _ in range(PLACES))
        with _connect(path) as another:  # they are all taken: the next one is told
            assert _answer(another)["error"]["code"] == "busy"

    attacked = _Attacked(path, hold_all)
    loop = _loop(home_site, state=tmp_path / "held", run=run, timeout_s=60)
    started = time.monotonic()
    loop.run(attacked)
    took = time.monotonic() - started
    try:
        assert len(held) == PLACES
        assert loop.failing_passes.consecutive == 0
        assert attacked.waited == quiet.waited
        assert took < 30  # one caller waited for would be 60
    finally:
        for caller in held:
            caller.close()


def _hang(path: Path) -> None:
    with _connect(path) as caller:
        caller.recv(1)


def _stop_halfway(path: Path) -> None:
    with _connect(path) as caller:
        caller.sendall(STATUS[:9])
        caller.recv(1)


def _flood(path: Path) -> None:
    with _connect(path) as caller:
        for _ in range(64):
            caller.sendall(b"x" * 65_536)


def _leave(path: Path) -> None:
    with _connect(path) as caller:
        caller.sendall(STATUS)


def _send_rubbish(path: Path) -> None:
    with _connect(path) as caller:
        caller.sendall(b"\xff\x00{[\n" * 50)
        caller.recv(1)


def _never_read(path: Path) -> None:
    with _connect(path) as caller:
        caller.sendall(STATUS)
        time.sleep(0.05)


ATTACKS = (_hang, _stop_halfway, _flood, _leave, _send_rubbish, _never_read)


def test_a_mob_of_bad_callers_fails_no_pass_and_leaves_nothing_behind(
    home_site: FakeSite, tmp_path: Path, run: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = run / "api.sock"
    over = threading.Event()
    told: list[str] = []
    afterwards: list[str] = []
    #: How often each was tried; most of them end in an error of the caller's own.
    done = dict.fromkeys((each.__name__ for each in ATTACKS), 0)

    def attack(way: Callable[[Path], None]) -> None:
        while not over.is_set():
            with suppress(OSError):
                done[way.__name__] += 1
                way(path)

    def ask() -> str:
        with _connect(path) as caller:
            with suppress(BrokenPipeError):
                caller.sendall(STATUS)
            answer = _answer(caller)
        return "ok" if answer["ok"] else answer["error"]["code"]

    def keep_asking() -> None:
        while not over.is_set():
            try:
                told.append(ask())
            except BlockingIOError:  # more callers wait than the system holds: it says so at once
                told.append("full")
            time.sleep(0.01)

    mob = [threading.Thread(target=attack, args=(way,), daemon=True) for way in ATTACKS * 2]
    mob.append(threading.Thread(target=keep_asking, daemon=True))

    class Stop(_Attacked):
        def wait(self, timeout: float | None = None) -> bool:
            time.sleep(0.05)  # so the passes meet the mob
            if len(self.waited) == PASSES:  # the last wait: the mob goes home, the socket still answers
                over.set()
                for each in mob:
                    each.join(10)
                end = time.monotonic() + 10
                while afterwards[-1:] != ["ok"] and time.monotonic() < end:
                    afterwards.append(ask())
            return super().wait(timeout)

    loop = _loop(home_site, state=tmp_path / "state", run=run, timeout_s=1)
    stop = Stop(path, lambda: [each.start() for each in mob])
    with caplog.at_level(logging.WARNING):
        loop.run(stop)
    assert loop.failing_passes.consecutive == 0
    assert len(stop.waited) == PASSES + 1
    assert all(done.values()), done
    assert told
    assert set(told) <= {"ok", "busy", "full", "not_ready"}
    assert afterwards[-1] == "ok"
    assert [r.getMessage() for r in caplog.records if "socket" in r.getMessage().lower()] == []
    end = time.monotonic() + 10
    while _callers():
        assert time.monotonic() < end
        time.sleep(0.01)
    assert not path.exists()
