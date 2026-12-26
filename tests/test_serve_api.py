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
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.serve import ServeLoop
from soundtouch_watchdog.application.state import FailingPasses
from soundtouch_watchdog.composition import build_testing, serve_config
from soundtouch_watchdog.domain.errors import StartMessageUndeliveredError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from soundtouch_watchdog.adapters.memory.site import FakeSite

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
    loop = rig.loop()
    with caplog.at_level(logging.INFO):
        loop.run(ClockedStop(FakeClock(NOW), waits=2))
    warned = [r.getMessage() for r in caplog.records if "status" in r.getMessage() and r.levelno == logging.WARNING]
    assert len(warned) == 1
    assert str(rig.path) in warned[0]
    assert "not a socket" in warned[0]
    assert loop.failing_passes.consecutive == 0
    assert any("pass" in r.getMessage() and r.levelno == logging.INFO for r in caplog.records)
    assert rig.path.read_text(encoding="utf-8") == "mine"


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
