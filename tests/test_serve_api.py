"""``serve`` answers other programs while it runs, and watches on when it cannot."""

from __future__ import annotations

import json
import logging
import socket
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

import pytest
from api_world import SET_ENTRY, stored_sample
from message_levels import every_message

from soundtouch_watchdog.adapters.config.api_settings import ApiSettings
from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    StateSettings,
    WatchdogSettings,
    WifiSettings,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, ManualMonotonic
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServeSeams
from soundtouch_watchdog.application.state import FailingPasses
from soundtouch_watchdog.composition import build_testing, serve_config
from soundtouch_watchdog.domain.errors import StartMessageUndeliveredError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from contextlib import AbstractContextManager

    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.site import SiteAccess

NOW = 1_790_519_120


@dataclass
class _Rig:
    site: FakeSite
    state: Path
    run: Path
    wifi: bool = False
    api: dict[str, Any] = field(default_factory=dict[str, Any])

    @property
    def path(self) -> Path:
        return self.run / "api.sock"

    def loop(self, notifier: SpyNotifier | None = None) -> ServeLoop:
        settings = WatchdogSettings(
            service_url="http://192.0.2.10:8000",
            clock_tolerance_s=30 * 86_400,
            intervals=Intervals(site_pass_s=600, station_pass_s=86_400, pass_deadline_s=300),
            alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=0),
            messages=every_message(),
            state=StateSettings(directory=str(self.state)),
            wifi=WifiSettings(enabled=self.wifi),
            api=ApiSettings(**self.api),
        )
        doubles = ServeDoubles(runtime_directory=str(self.run))
        services = build_testing(site=self.site, now=NOW, doubles=doubles)
        return services.serve_loop(settings, notifiers=(notifier or SpyNotifier("ntfy"),))


@pytest.fixture
def rig(home_site: FakeSite, tmp_path: Path) -> Iterator[_Rig]:
    # tmp_path is too long for a socket's address on some hosts.
    with TemporaryDirectory(prefix="stw-") as directory:
        yield _Rig(home_site, tmp_path / "state", Path(directory))


def _ask(path: Path, command: str = "status") -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as caller:
        caller.settimeout(10)
        caller.connect(str(path))
        caller.sendall(json.dumps({"version": 1, "command": command}).encode() + b"\n")
        with caller.makefile("rb") as answer:
            return json.loads(answer.read())


class _LookedAt(ClockedStop):
    """Acts each time the loop looks at its stop while the socket is there: before every pass and after the last."""

    def __init__(self, path: Path, act: Callable[[], object]) -> None:
        super().__init__(FakeClock(NOW), waits=1)
        self._path = path
        self._act = act

    def is_set(self) -> bool:
        if self._path.exists():
            self._act()
        return super().is_set()


def test_a_running_serve_says_what_its_last_pass_left(rig: _Rig) -> None:
    seen: list[dict[str, Any]] = []
    rig.loop().run(_LookedAt(rig.path, lambda: seen.append(_ask(rig.path))))
    assert seen[0]["error"]["code"] == "not_ready"
    last = seen[-1]
    assert (last["ok"], last["data"]["site"]) == (True, "home")
    assert last["data"]["speakers"]
    assert not rig.path.exists()


def test_the_failures_a_restart_loaded_are_told_before_the_first_pass(rig: _Rig) -> None:
    loop = rig.loop()
    store = loop.ports.store
    with store.lock():
        store.save(replace(store.load(), failing_passes=FailingPasses(consecutive=7, since=NOW - 4200)))
    seen: list[dict[str, Any]] = []
    loop.run(_LookedAt(rig.path, lambda: seen.append(_ask(rig.path))))
    assert seen[0]["error"]["code"] == "not_ready"
    assert seen[0]["error"]["failing"] == {"count": 7, "since_at": NOW - 4200}
    assert seen[-1]["data"]["failing"] is None


def test_nobody_can_ask_before_the_start_message_went_out(rig: _Rig) -> None:
    there: list[bool] = []
    ntfy = SpyNotifier("ntfy", on_send=lambda _message: there.append(rig.path.exists()))
    rig.loop(ntfy).run(ClockedStop(FakeClock(NOW), waits=0))
    assert there[0] is False


def test_a_serve_that_could_not_announce_itself_opens_nothing(rig: _Rig) -> None:
    with pytest.raises(StartMessageUndeliveredError):
        rig.loop(SpyNotifier("ntfy", fails_with="refused")).run(ClockedStop(FakeClock(NOW), waits=0))
    assert not rig.path.exists()


def test_the_socket_is_gone_when_the_loop_ends_by_an_exception(rig: _Rig) -> None:
    def broken() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        rig.loop().run(_LookedAt(rig.path, broken))
    assert not rig.path.exists()


def test_a_socket_that_cannot_be_opened_is_one_warning_and_the_watching_goes_on(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    rig.path.write_text("mine", encoding="utf-8")
    clock = FakeClock(NOW)
    loop = _ticking(rig, clock)
    with caplog.at_level(logging.INFO):
        loop.run(ClockedStop(clock, waits=6))
    warned = [r.getMessage() for r in caplog.records if "status" in r.getMessage() and r.levelno == logging.WARNING]
    assert len(warned) == 1
    assert str(rig.path) in warned[0]
    assert "not a socket" in warned[0]
    assert loop.failing_passes.consecutive == 0
    assert sum("site pass: " in r.getMessage() for r in caplog.records) >= 3
    assert rig.path.read_text(encoding="utf-8") == "mine"


def _ticking(rig: _Rig, clock: FakeClock) -> ServeLoop:
    """The loop on ``clock``, which its stop moves, so that pass after pass comes due."""
    config = serve_config(WatchdogSettings(service_url="http://192.0.2.10:8000"), notifiers=["ntfy"])
    return ServeLoop(replace(rig.loop().ports, clock=clock), config)


class _ActsAfter(ClockedStop):
    """Acts once a given wait between two passes is over: ``acts`` by the number of that wait, from 1."""

    def __init__(self, clock: FakeClock, *, waits: int, acts: Mapping[int, Callable[[], object]]) -> None:
        super().__init__(clock, waits=waits)
        self._acts = acts

    def wait(self, timeout: float | None = None) -> bool:
        ended = super().wait(timeout)
        act = self._acts.get(len(self.waited))
        if act is not None:
            act()
        return ended


def _about_the_socket(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [(r.levelno, r.getMessage()) for r in caplog.records if "ask for the status" in r.getMessage()]


def test_a_socket_whose_place_is_taken_at_the_start_opens_once_the_place_is_free(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    rig.path.write_text("mine", encoding="utf-8")
    seen: list[dict[str, Any]] = []
    acts = {2: rig.path.unlink, 5: lambda: seen.append(_ask(rig.path)), 6: lambda: seen.append(_ask(rig.path))}
    clock = FakeClock(NOW)
    with caplog.at_level(logging.INFO):
        _ticking(rig, clock).run(_ActsAfter(clock, waits=6, acts=acts))
    assert [answer["ok"] for answer in seen] == [True, True]
    assert [level for level, _said in _about_the_socket(caplog)] == [logging.WARNING, logging.INFO]
    assert not rig.path.exists()


def test_another_reason_for_no_socket_is_a_warning_of_its_own(rig: _Rig, caplog: pytest.LogCaptureFixture) -> None:
    rig.path.write_text("mine", encoding="utf-8")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as other:

        def taken_by_another_process() -> None:
            rig.path.unlink()
            other.bind(str(rig.path))
            other.listen(8)

        clock = FakeClock(NOW)
        _ticking(rig, clock).run(_ActsAfter(clock, waits=6, acts={2: taken_by_another_process}))
    warned = [said for level, said in _about_the_socket(caplog) if level == logging.WARNING]
    assert len(warned) == 2
    assert "not a socket" in warned[0]
    assert "another process answers there" in warned[1]


class _Hangs:
    """A listener whose opening outlasts every timer that runs at that moment."""

    def __init__(self, timers: RecordingTimers) -> None:
        self._timers = timers

    def open(self) -> None:
        self._timers.fire_all()
        raise OSError("gave up")

    def close(self) -> None:
        """Nothing was opened."""


def test_an_opening_that_hangs_ends_at_the_deadline_and_leaves_none_running(rig: _Rig) -> None:
    exits: list[int] = []
    timers = RecordingTimers()
    clock = FakeClock(NOW)
    config = serve_config(WatchdogSettings(service_url="http://192.0.2.10:8000"), notifiers=["ntfy"])
    deadline = ProcessDeadline(timers=timers, exit_process=exits.append, monotonic=ManualMonotonic(), dump=lambda: None)
    ports = replace(rig.loop().ports, clock=clock, listener=_Hangs(timers))
    ServeLoop(ports, config, seams=ServeSeams(deadline=deadline)).run(ClockedStop(clock, waits=1))
    assert exits == [70, 70, 70], "at the start and after each of the two passes"
    assert timers.running == 0


def test_a_stop_asked_for_during_a_pass_is_not_kept_waiting_for_the_socket(rig: _Rig) -> None:
    rig.path.write_text("mine", encoding="utf-8")
    clock = FakeClock(NOW)
    stop = ClockedStop(clock, waits=1)
    loop = _ticking(rig, clock)
    listener, opened = loop.ports.listener, list[str]()
    assert listener is not None

    class _Counted:
        def open(self) -> None:
            opened.append("tried")
            listener.open()

        def close(self) -> None:
            listener.close()

    def stopped_while_it_reads() -> AbstractContextManager[SiteAccess]:
        stop.set()
        return loop.ports.open_site()

    config = serve_config(WatchdogSettings(service_url="http://192.0.2.10:8000"), notifiers=["ntfy"])
    ServeLoop(replace(loop.ports, listener=_Counted(), open_site=stopped_while_it_reads), config).run(stop)
    assert opened == ["tried"], "at the start alone"


class _BrokenAtTheEnd:
    def open(self) -> None:
        """Nothing to do."""

    def close(self) -> None:
        raise RuntimeError("cannot join")


def _broken_loop(rig: _Rig) -> ServeLoop:
    loop = rig.loop()
    config = serve_config(WatchdogSettings(service_url="http://192.0.2.10:8000"), notifiers=["ntfy"])
    return ServeLoop(replace(loop.ports, listener=_BrokenAtTheEnd()), config)


def test_a_socket_that_cannot_be_closed_is_one_warning_and_serve_ends_as_always(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        _broken_loop(rig).run(ClockedStop(FakeClock(NOW), waits=1))
    said = [r.getMessage() for r in caplog.records]
    assert [each for each in said if "cannot join" in each and "status" in each] != []
    assert said[-1] == "serve stopped"


def test_a_socket_that_cannot_be_closed_hides_no_reason_of_the_end(rig: _Rig) -> None:
    class _Interrupted(ClockedStop):
        def is_set(self) -> bool:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _broken_loop(rig).run(_Interrupted(FakeClock(NOW), waits=1))


def test_switched_off_there_is_no_socket_and_no_board(rig: _Rig) -> None:
    rig.api = {"enabled": False}
    loop = rig.loop()
    assert (loop.ports.listener, loop.ports.board) == (None, None)


def test_with_sampling_off_the_wifi_questions_open_no_database(rig: _Rig) -> None:
    seen: list[dict[str, Any]] = []
    rig.loop().run(_LookedAt(rig.path, lambda: seen.append(_ask(rig.path, "wifi_now"))))
    assert seen[-1]["data"]["sampling"] is False
    assert not (rig.state / DB_FILE_NAME).exists()


def test_with_sampling_on_the_wifi_answer_reads_the_samples_beside_the_state(rig: _Rig) -> None:
    rig.wifi = True
    loop = rig.loop()
    listener = loop.ports.listener
    assert listener is not None
    rig.state.mkdir(mode=0o700, exist_ok=True)
    with WatchdogDb.open(rig.state / DB_FILE_NAME) as db:
        db.write_round([stored_sample(NOW - 60)])
        db.record_wifi_set([SET_ENTRY], read_at=NOW)
    listener.open()
    try:
        answer = _ask(rig.path, "wifi_now")
    finally:
        listener.close()
    assert [(each["name"], each["signal_dbm"]) for each in answer["data"]["speakers"]] == [("Speaker A", -61)]


def test_without_a_place_for_it_there_is_no_socket_and_a_line_says_so(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    rig.run = Path()
    doubles = ServeDoubles()
    assert doubles.runtime_directory == ""
    services = build_testing(site=rig.site, now=NOW, doubles=doubles)
    settings = WatchdogSettings(service_url="http://192.0.2.10:8000", state=StateSettings(directory=str(rig.state)))
    with caplog.at_level(logging.INFO):
        assert services.serve_loop(settings, notifiers=(SpyNotifier("ntfy"),)).ports.listener is None
    (said,) = [record for record in caplog.records if "socket_path" in record.getMessage()]
    assert said.levelno == logging.INFO
