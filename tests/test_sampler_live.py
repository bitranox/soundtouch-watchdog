"""The Wi-Fi sampler on its real pieces: the probe, the speaker shell, the database, a listening socket.

The sampler, :class:`WifiProbe`, :class:`SpeakerShell` and :class:`WatchdogDb` are the production
classes; the speakers are 127.0.0.1 with a real listening socket as their port, and ``#!/bin/sh``
stand-ins named ``ssh`` and ``ssh-keygen`` in ``tmp_path`` (the keygen exits 0, so every address
reads as known and no first-contact lock is taken). Only the wall clock is a :class:`FakeClock` and
the stop a :class:`ClockedStop`, whose waits move that clock, so rounds come at once on the grid.
"""

from __future__ import annotations

import shlex
import socket
import sqlite3
import time
import tracemalloc
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from ssh_stand_in import write_program

from soundtouch_watchdog.adapters.config.watchdog import SshSettings
from soundtouch_watchdog.adapters.memory.serve import ClockedStop
from soundtouch_watchdog.adapters.memory.site import FakeClock
from soundtouch_watchdog.adapters.process import OutputCaps
from soundtouch_watchdog.adapters.speaker.ssh import SpeakerShell
from soundtouch_watchdog.adapters.speaker.wifi_probe import WifiProbe
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.sampler import Sampler, SamplerConfig, SamplerPorts
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import STATION_MARKER, Interface, NetworkState, WifiSetEntry

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.os_linux

FIXTURES = Path(__file__).parent / "fixtures" / "wifi"
LINK = (FIXTURES / "iw_link_connected.txt").read_text(encoding="utf-8").rstrip("\n") + "\n"
STATION = (FIXTURES / "iw_station_dump.txt").read_text(encoding="utf-8")
#: 12:00:00 UTC, a whole hour.
NOON = 1_765_022_400
MINUTE = 60
TCP_TIMEOUT_S = 3.0
SSH_TIMEOUT_S = 5
#: 16 MiB, far past the shell's stdout cap: a finite flood, never an endless stream.
FLOOD = "head -c 16777216 /dev/zero"


@pytest.fixture
def listening() -> Iterator[int]:
    """A port on 127.0.0.1 that takes a TCP connect (never accepted: the probe closes at once)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(64)
        yield int(server.getsockname()[1])


def _shell(tmp_path: Path, body: str) -> SpeakerShell:
    write_program(tmp_path / "ssh", body)
    write_program(tmp_path / "ssh-keygen", "exit 0")
    return SpeakerShell(SshSettings(binary=str(tmp_path / "ssh")), state_dir=tmp_path)


def _printing_iw(tmp_path: Path, *, log: Path | None = None, sleep_s: int = 0) -> SpeakerShell:
    # The output is cat from a file: the stand-in prints the fixtures byte for byte.
    out = tmp_path / "stdout.txt"
    out.write_text(f"{LINK}{STATION_MARKER}\n{STATION}", encoding="utf-8")
    logged = "" if log is None else f"echo started >> {shlex.quote(str(log))}\n"
    slept = f"sleep {sleep_s}\n" if sleep_s else ""
    return _shell(tmp_path, f"{logged}{slept}cat {shlex.quote(str(out))}")


def _speakers(count: int) -> list[WifiSetEntry]:
    return [
        WifiSetEntry(
            device_id=f"F0F00000000{number}",
            name=f"Speaker {number}",
            address=SpeakerAddress("127.0.0.1"),
            state=NetworkState.WIFI,
            interface=Interface("wlan0"),
        )
        for number in range(1, count + 1)
    ]


def _database(tmp_path: Path, speakers: int) -> Path:
    path = tmp_path / DB_FILE_NAME
    with WatchdogDb.open(path) as db:
        db.record_wifi_set(_speakers(speakers), read_at=NOON)
    return path


def _sampler(path: Path, shell: SpeakerShell, clock: FakeClock, *, port: int, max_parallel: int = 8) -> Sampler:
    config = SamplerConfig(
        interval_s=MINUTE, exclude=frozenset(), max_parallel=max_parallel, retention_s=14 * 86_400, tz=None
    )
    probe = WifiProbe(shell, tcp_timeout_s=TCP_TIMEOUT_S, ssh_timeout_s=SSH_TIMEOUT_S, port=port)
    return Sampler(
        config,
        SamplerPorts(open_store=lambda: WatchdogDb.open(path), prober=probe, clock=clock, monotonic=clock.monotonic),
    )


def _rows(path: Path) -> list[tuple[str, int, str, int, str | None]]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "SELECT device_id, ts, ssh_outcome, reachable, ssid FROM sample ORDER BY ts, device_id"
        ).fetchall()
    connection.close()
    return [(str(r[0]), int(r[1]), str(r[2]), int(r[3]), r[4]) for r in rows]


def test_two_rounds_write_two_rows_per_speaker_on_the_grid_into_the_real_file(tmp_path: Path, listening: int) -> None:
    path = _database(tmp_path, speakers=2)
    clock = FakeClock(NOON + 50)
    _sampler(path, _printing_iw(tmp_path), clock, port=listening).run(ClockedStop(clock, waits=2))
    first, second = NOON + MINUTE, NOON + 2 * MINUTE
    assert _rows(path) == [
        ("F0F000000001", first, "ok", 1, "Example-SSID"),
        ("F0F000000002", first, "ok", 1, "Example-SSID"),
        ("F0F000000001", second, "ok", 1, "Example-SSID"),
        ("F0F000000002", second, "ok", 1, "Example-SSID"),
    ]


def test_a_stop_during_the_first_probe_returns_within_that_probe_and_starts_no_later_one(
    tmp_path: Path, listening: int
) -> None:
    # Three speakers in waves of one, each ssh taking 2 s: a sampler that ignored the stop between
    # waves would start two more and take 6 s.
    path = _database(tmp_path, speakers=3)
    log = tmp_path / "ssh.log"
    clock = FakeClock(NOON + 50)
    stop = ClockedStop(clock, waits=5)
    sampler = _sampler(path, _printing_iw(tmp_path, log=log, sleep_s=2), clock, port=listening, max_parallel=1)
    sampler.start(stop)
    try:
        deadline = time.monotonic() + 5.0
        while not log.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert log.exists()
        stop.set()
        stopped = time.monotonic()
        sampler.join(TCP_TIMEOUT_S + SSH_TIMEOUT_S + 5.0)
        elapsed = time.monotonic() - stopped
    finally:
        stop.set()
        sampler.join(15.0)
    assert not sampler.alive
    assert elapsed < TCP_TIMEOUT_S + SSH_TIMEOUT_S
    assert log.read_text(encoding="utf-8").splitlines() == ["started"]
    # The probe that ran is a real measurement: it is written.
    assert [row[0] for row in _rows(path)] == ["F0F000000001"]


def _round_peak(directory: Path, *, speakers: int, port: int) -> int:
    """The traced peak of one round of ``speakers`` flooding speakers, every thread's allocations counted."""
    directory.mkdir()
    path = _database(directory, speakers=speakers)
    clock = FakeClock(NOON + 50)
    sampler = _sampler(path, _shell(directory, FLOOD), clock, port=port)
    tracemalloc.start()
    try:
        sampler.run(ClockedStop(clock, waits=1))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(_rows(path)) == speakers
    return peak


def test_a_round_of_eight_flooding_speakers_holds_no_more_than_their_capped_output_over_a_round_of_one(
    tmp_path: Path, listening: int
) -> None:
    # A first round warms what any round imports or caches once, so neither measured round pays it.
    _round_peak(tmp_path / "warm", speakers=1, port=listening)
    one = _round_peak(tmp_path / "one", speakers=1, port=listening)
    eight = _round_peak(tmp_path / "eight", speakers=8, port=listening)
    caps = OutputCaps()
    # Seven more probes run at once. Each holds at most its capped stdout and stderr (80 KiB) and,
    # for the moment the output is cut, one copy of them: 2 x 80 KiB, which also covers its worker
    # thread, its child's bookkeeping and its sample (measured: about 25 KiB a probe). 16 MiB each
    # read whole would be 112 MiB more; a buffered reader per pipe, 256 KiB a probe, 1.75 MiB.
    assert eight - one < 7 * 2 * (caps.stdout + caps.stderr)
