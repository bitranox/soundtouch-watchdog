"""What the settings and the host say reaches the status socket."""

from __future__ import annotations

import grp
import json
import os
import socket
import stat
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

import pytest
from api_world import NOW, SET_ENTRY, STATUS, stored_sample

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.config.api_settings import ApiSettings
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, WifiSettings
from soundtouch_watchdog.adapters.memory.access_points import NamedAccessPoints
from soundtouch_watchdog.adapters.memory.site import FakeClock
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.live_status import ServedSite, StatusBoard
from soundtouch_watchdog.composition import StatusHost, status_listener_for

if TYPE_CHECKING:
    from collections.abc import Iterator

RADIO = "00:00:5e:00:53:1c"


@pytest.fixture
def board() -> StatusBoard:
    """A board that shows the example site."""
    shown = StatusBoard()
    shown.completed(STATUS)
    return shown


@pytest.fixture
def run() -> Iterator[Path]:
    # tmp_path is too long for a socket's address on some hosts.
    with TemporaryDirectory(prefix="stw-") as directory:
        yield Path(directory)


def _connected(path: Path) -> socket.socket:
    caller = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    caller.settimeout(3)
    caller.connect(str(path))
    return caller


def _ask(path: Path, command: str) -> dict[str, Any]:
    with _connected(path) as caller:
        caller.sendall(json.dumps({"version": 1, "command": command}).encode() + b"\n")
        with caller.makefile("rb") as answer:
            return json.loads(answer.readline())["data"]


def _wifi_now(run: Path, *, names: NamedAccessPoints, **wifi: Any) -> dict[str, Any]:
    """What a socket built from these ``[watchdog.wifi]`` settings answers."""
    database = run / DB_FILE_NAME
    with WatchdogDb.open(database) as db:
        db.write_round([stored_sample(NOW - 60)])
        db.record_wifi_set([SET_ENTRY], read_at=NOW)
    listener = status_listener_for(
        WatchdogSettings(service_url="http://192.0.2.10:8000", wifi=WifiSettings(enabled=True, **wifi)),
        served=ServedSite(board=StatusBoard(), state_path=database.parent / "state.json", notifiers=()),
        clock=FakeClock(NOW),
        host=StatusHost(names=names, runtime_directory=str(run)),
    )
    assert listener is not None
    listener.open()
    try:
        # The first question starts the look-up of the names, in the background; the second has them.
        _ask(run / "api.sock", "wifi_now")
        for asking in [thread for thread in threading.enumerate() if thread.name == "page-names"]:
            asking.join(10)
        return _ask(run / "api.sock", "wifi_now")
    finally:
        listener.close()


@pytest.mark.parametrize("directory", ["/run/example", ""])
def test_the_runtime_directory_is_the_one_systemd_names(directory: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if directory:
        monkeypatch.setenv("RUNTIME_DIRECTORY", directory)
    else:
        monkeypatch.delenv("RUNTIME_DIRECTORY", raising=False)
    assert StatusHost.this_one().runtime_directory == directory


def test_the_group_the_time_and_the_version_reach_the_socket(run: Path, board: StatusBoard) -> None:
    path = run / "asked.sock"
    api = ApiSettings(socket_path=str(path), group=grp.getgrgid(os.getgid()).gr_name, request_timeout_s=1)
    listener = status_listener_for(
        WatchdogSettings(service_url="http://192.0.2.10:8000", api=api),
        served=ServedSite(board=board, state_path=run / "state.json", notifiers=()),
        clock=FakeClock(NOW),
        host=StatusHost(names=NamedAccessPoints(), runtime_directory=""),
    )
    assert listener is not None
    listener.open()
    try:
        assert stat.S_IMODE(path.stat().st_mode) == 0o660
        assert _ask(path, "status")["watchdog_version"] == __init__conf__.version
        with _connected(path) as silent:
            # The caller itself waits 3 s, less than the time a setting left out would give.
            assert silent.recv(1) == b""
    finally:
        listener.close()


def test_the_interval_the_levels_and_the_names_by_hand_reach_the_answer(run: Path) -> None:
    names = NamedAccessPoints({RADIO: "looked-up"})
    told = _wifi_now(
        run,
        names=names,
        sample_interval_s=300,
        good_dbm=-40,
        fair_dbm=-50,
        weak_dbm=-60,
        access_points={RADIO: "By hand"},
    )
    assert (told["interval_s"], told["limits_dbm"]) == (300, {"good": -40, "fair": -50, "weak": -60})
    (link,) = told["speakers"]
    assert (link["level"], link["access_point"]["name"]) == ("very_weak", "By hand")


@pytest.mark.parametrize(("asked", "name"), [(True, "looked-up"), (False, None)])
def test_the_network_is_asked_for_names_only_when_the_settings_say_so(run: Path, asked: bool, name: str | None) -> None:
    names = NamedAccessPoints({RADIO: "looked-up"})
    (link,) = _wifi_now(run, names=names, access_point_dns=asked)["speakers"]
    assert link["access_point"]["name"] == name
    assert bool(names.asked) is asked
