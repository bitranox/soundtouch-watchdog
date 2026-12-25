"""``serve`` runs the Wi-Fi sampler while ``[watchdog.wifi] enabled`` is on, and nothing at all while it is off.

The loop runs on the real state store in ``tmp_path`` and the serve doubles; the sampler is the real
:class:`~soundtouch_watchdog.application.sampler.Sampler` on its own thread, its store opened through a
:class:`StoreOpener` (or the real :class:`WatchdogDb` where the file itself is the point). The loop and
the sampler share one :class:`SharedStop`: the loop's waits move the fake clock, the sampler's wait on
a real event that the loop's stop sets. Where a test counts restarts, the stop's ``on_check`` waits
for the sampler's thread to end before every pass, so a check never races the thread.
"""

from __future__ import annotations

import dataclasses
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from message_levels import every_message

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    StateSettings,
    WatchdogSettings,
    WifiSettings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.memory.wifi import MemoryWifiStore, ScriptedProber, SharedStop, StoreOpener
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.adapters.store.sqlite import (
    DB_FILE_NAME,
    PerCallWifiSet,
    WatchdogDb,
    set_aside_if_damaged,
)
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.sampler import Sampler, SamplerConfig, SamplerPorts
from soundtouch_watchdog.application.serve import SAMPLER_JOIN_MARGIN_S, ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.composition import build_testing

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from pathlib import Path

    import pytest

    from soundtouch_watchdog.application.ports import SamplerStore, WifiSetStore

NOW = 1_790_519_120
LOOP_LOGGER = "soundtouch_watchdog.application.serve"
RESTARTED = "the Wi-Fi sampler's thread ended"


@dataclass
class Rig:
    """One serve loop's world on the real state store."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore

    @property
    def db_path(self) -> Path:
        return self.store.path.with_name(DB_FILE_NAME)

    def loop(
        self,
        notifier: SpyNotifier,
        *,
        sampler: Sampler,
        wifi_set: WifiSetStore | None = None,
        check: Callable[[int], Path | None] | None = None,
        probe_s: float | None = None,
    ) -> ServeLoop:
        config = serve_config(self.settings, notifiers=[notifier.name])
        if probe_s is not None:
            config = dataclasses.replace(config, wifi_probe_s=probe_s)
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=(notifier,),
            clock=self.clock,
            check_wifi_db=check,
            wifi_set=wifi_set,
            sampler=sampler,
        )
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=ManualMonotonic())
        return ServeLoop(ports, config, seams=ServeSeams(deadline=deadline))


def _no_exit(code: int) -> None:
    raise AssertionError(f"the deadline ended the process with {code}")


def _settings(tmp_path: Path, *, wifi: bool = False) -> WatchdogSettings:
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=600, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=0),
        messages=every_message(),
        state=StateSettings(directory=str(tmp_path / "state")),
        wifi=WifiSettings(enabled=wifi),
    )


def _rig(site: FakeSite, tmp_path: Path) -> Rig:
    settings = _settings(tmp_path)
    clock = FakeClock(NOW)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    return Rig(site=site, settings=settings, clock=clock, store=store)


def _sampler(open_store: Callable[[], AbstractContextManager[SamplerStore]]) -> Sampler:
    # Its own clock, 40 s before a grid minute: its thread waits on the real event until serve stops.
    config = SamplerConfig(interval_s=60, exclude=frozenset(), max_parallel=8, retention_s=14 * 86_400, tz=None)
    clock = FakeClock(NOW + 20)
    return Sampler(
        config,
        SamplerPorts(open_store=open_store, prober=ScriptedProber(), clock=clock, monotonic=clock.monotonic),
    )


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]


def _restarts(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOOP_LOGGER and record.getMessage().startswith(RESTARTED)
    ]


def _newer_database(path: Path) -> None:
    # A file a newer release wrote: schema version 2, which this release does not know.
    path.parent.mkdir(parents=True, exist_ok=True)
    WatchdogDb.open(path, now=lambda: NOW).close()
    with sqlite3.connect(path, autocommit=True) as connection:
        connection.execute("INSERT INTO schema_version (version, applied_at) VALUES (2, ?)", (NOW,))
    connection.close()


def _schema_version(path: Path) -> int:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        return int(connection.execute("SELECT max(version) FROM schema_version").fetchone()[0])
    finally:
        connection.close()


def test_the_sampler_starts_after_the_start_message_and_serve_returns_once_it_ended(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path)
    # Closing takes a moment: a loop that did not wait for the sampler would return before it closed.
    opener = StoreOpener(MemoryWifiStore([]), close_delay_s=0.3)
    sampler = _sampler(opener)
    alive_at_send: list[bool] = []
    ntfy = SpyNotifier("ntfy", on_send=lambda _message: alive_at_send.append(sampler.alive))
    rig.loop(ntfy, sampler=sampler).run(SharedStop(rig.clock, waits=1))
    assert "started" in ntfy.sent[0].subject
    # The start message went out before the sampler's thread existed.
    assert alive_at_send[0] is False
    assert opener.opened == ["wifi-sampler"]
    assert opener.closed == ["wifi-sampler"]
    assert not sampler.alive


def test_the_join_after_the_stop_gives_up_after_one_speakers_worst_case_and_the_margin(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path)
    held = threading.Event()
    sampler = _sampler(StoreOpener(MemoryWifiStore([]), hold_close=held))
    loop = rig.loop(SpyNotifier("ntfy"), sampler=sampler, probe_s=0.5)
    started = time.monotonic()
    try:
        loop.run(SharedStop(rig.clock, waits=0))
        elapsed = time.monotonic() - started
        still_closing = sampler.alive
    finally:
        held.set()
        sampler.join(5.0)
    bound = 0.5 + SAMPLER_JOIN_MARGIN_S
    assert still_closing
    assert bound <= elapsed < bound + 2.0


def test_the_join_waits_one_speakers_worst_case_from_the_settings(tmp_path: Path) -> None:
    settings = _settings(tmp_path).model_copy(update={"wifi": WifiSettings(tcp_timeout_s=2.5, ssh_timeout_s=20)})
    assert serve_config(settings, notifiers=["ntfy"]).wifi_probe_s == 22.5


def test_a_dead_sampler_thread_is_logged_and_started_again_once_per_site_pass(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    opener = StoreOpener(MemoryWifiStore([]), fails_with=RuntimeError("the open broke"))
    sampler = _sampler(opener)
    # A station pass first (every start's), then two site passes.
    stop = SharedStop(rig.clock, waits=2, on_check=lambda: sampler.join(5.0))
    with caplog.at_level(logging.INFO):
        rig.loop(SpyNotifier("ntfy"), sampler=sampler).run(stop)
    restarts = _restarts(caplog)
    assert len(restarts) == 2
    assert all("RuntimeError: the open broke" in line for line in restarts)
    # The first start, then one per site pass: never at the station pass, never twice in one pass.
    assert opener.opened == ["wifi-sampler"] * 3
    assert all(r.levelno == logging.ERROR for r in caplog.records if r.getMessage().startswith(RESTARTED))


def test_a_database_a_newer_release_wrote_turns_sampling_off_for_the_run_and_the_passes_run_on(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    path = rig.db_path
    _newer_database(path)
    opens: list[str] = []

    def open_store() -> WatchdogDb:
        opens.append(threading.current_thread().name)
        return WatchdogDb.open(path)

    sampler = _sampler(open_store)
    stop = SharedStop(rig.clock, waits=2, on_check=lambda: sampler.join(5.0))
    loop = rig.loop(
        SpyNotifier("ntfy"),
        sampler=sampler,
        wifi_set=PerCallWifiSet(path),
        check=lambda now: set_aside_if_damaged(path, now=now),
    )
    with caplog.at_level(logging.INFO):
        loop.run(stop)
    errors = _errors(caplog)
    assert len(errors) == 1
    error = errors[0]
    assert str(path) in error
    assert "schema version 2, newer than 1" in error
    assert "Wi-Fi sampling is off until serve restarts" in error
    assert sampler.refused is not None
    # Ended on purpose: no site pass starts it again.
    assert opens == ["wifi-sampler"]
    assert _restarts(caplog) == []
    # The passes ran on, and the file is left as the newer release wrote it.
    assert loop.failing_passes.consecutive == 0
    with rig.store.lock():
        assert rig.store.load().watch.last_pass_at == NOW + 1200
    assert _schema_version(path) == 2


def test_with_sampling_off_serve_gets_no_wifi_port_and_creates_no_database(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    doubles = ServeDoubles()
    loop = build_testing(site=home_site, now=NOW, doubles=doubles).serve_loop(
        settings, notifiers=(SpyNotifier("ntfy"),)
    )
    ports = loop.ports
    assert (ports.sampler, ports.check_wifi_db, ports.wifi_set) == (None, None, None)
    assert doubles.sampler_shells == []
    loop.run(ClockedStop(FakeClock(NOW), waits=1))
    state_dir = state_file(settings.state).parent
    assert (state_dir / "state.json").exists()
    assert not any(path.name.startswith(DB_FILE_NAME) for path in state_dir.iterdir())


def test_with_sampling_on_serve_gets_the_three_and_the_probes_share_the_clock_setters_shell(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path, wifi=True)
    doubles = ServeDoubles()
    loop = build_testing(site=home_site, now=NOW, doubles=doubles).serve_loop(
        settings, notifiers=(SpyNotifier("ntfy"),)
    )
    ports = loop.ports
    assert isinstance(ports.sampler, Sampler)
    assert isinstance(ports.wifi_set, PerCallWifiSet)
    assert ports.check_wifi_db is not None
    [setter_shell] = doubles.clock_setter.shells
    [sampler_shell] = doubles.sampler_shells
    # One shell: a speaker's first ssh contact is serialised across the clock repair and the probes.
    assert sampler_shell is setter_shell
    state_dir = state_file(settings.state).parent
    assert sampler_shell.known_hosts == state_dir / "known_hosts"
    # The check finds no file and makes none; nothing was created by building the loop.
    assert ports.check_wifi_db(NOW) is None
    assert not (state_dir / DB_FILE_NAME).exists()
    # It checks the file beside the state file: a damaged one there is moved aside.
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / DB_FILE_NAME).write_bytes(b"not a database" * 512)
    assert ports.check_wifi_db(NOW) == state_dir / f"{DB_FILE_NAME}.corrupt-{NOW}"
