"""The looks between two passes, end to end in the serve loop: a stuck speaker is pressed minutes after it got stuck.

The loop runs on a fake clock: a station pass at ``T0``, a site pass every ten minutes, and a look
every minute between them. Every wait moves the clock by its whole length, so ``waits`` is about the
number of minutes a run covers. The speakers, the state file and the key presser are the real
adapters over the in-process site.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from message_levels import every_message

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    RepairSettings,
    StateSettings,
    WatchdogSettings,
    WedgedRepairSettings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    PEER,
    SERVICE,
    TARGET,
    account_site,
    orion_rows,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.wedge_repair import WedgeResult

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager
    from pathlib import Path

    import pytest

    from soundtouch_watchdog.application.site import SiteAccess
    from soundtouch_watchdog.domain.readings import DeviceRef
    from soundtouch_watchdog.domain.wedge_repair import WedgeRecord

T0 = 1_790_520_000
MINUTE = 60
SITE_S = 600
LOOP_LOGGER = "soundtouch_watchdog.application.serve"


def _plays(device: DeviceRef, source: str) -> bytes:
    return f'<nowPlaying deviceID="{device.device_id}" source="{source}"/>'.encode()


def _press(device: DeviceRef) -> list[tuple[str, str, str]]:
    return [(device.ip, "press", "POWER"), (device.ip, "release", "POWER")]


@dataclass
class Rig:
    """One serve loop's world, and what happens to the site at which second after ``T0``."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock = field(default_factory=lambda: FakeClock(T0))
    timers: RecordingTimers = field(default_factory=RecordingTimers)
    script: dict[int, Callable[[], None]] = field(default_factory=dict[int, "Callable[[], None]"])
    #: When each pass or look opened the site, in seconds after ``T0``.
    opened: list[int] = field(default_factory=list[int])

    def wedge(self, device: DeviceRef) -> None:
        speaker = self.site.speakers[device.ip]
        speaker.now_playing = _plays(device, "SETUP")
        speaker.after_press = (200, _plays(device, "STANDBY"))

    def run(self, *, waits: int) -> SpyNotifier:
        opener = site_opener(transport=self.site.transport(), clock=self.clock)

        def open_site() -> AbstractContextManager[SiteAccess]:
            now = self.clock.now() - T0
            for at in [at for at in self.script if at <= now]:
                self.script.pop(at)()
            self.opened.append(now)
            return opener(self.settings)

        notifier = SpyNotifier("ntfy")
        ports = ServePorts(
            open_site=open_site,
            store=self.store(),
            notifiers=(notifier,),
            clock=self.clock,
            key_presser=HttpKeyPresser(timeout_s=8.0, budget_s=30.0, transport=self.site.transport()),
        )
        deadline = ProcessDeadline(timers=self.timers, exit_process=_no_exit, monotonic=self.clock.monotonic)
        seams = ServeSeams(deadline=deadline, repair_wait=_no_wait)
        loop = ServeLoop(ports, serve_config(self.settings, notifiers=["ntfy"]), seams=seams)
        loop.run(ClockedStop(self.clock, waits=waits))
        return notifier

    def store(self) -> FileStateStore:
        return FileStateStore(state_file(self.settings.state), clock=self.clock, create=True)

    def wedges(self) -> Mapping[str, WedgeRecord]:
        store = self.store()
        with store.lock():
            return store.load().account_repairs.wedges


def _no_exit(_code: int) -> None:
    raise AssertionError("the pass deadline ended the process")


def _no_wait(_seconds: float) -> None:
    return None


def _rig(tmp_path: Path, *, enabled: bool = True, live: bool = True) -> Rig:
    site = account_site()
    # Nothing else is wrong, so no other alert's recheck runs between the passes.
    site.stored.update(dict.fromkeys(site.stored, stored_body(orion_rows())))
    for device in (TARGET, PEER):
        site.speakers[device.ip].now_playing = _plays(device, "STANDBY")
    settings = WatchdogSettings(
        service_url=SERVICE,
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=SITE_S, station_pass_s=86_400, pass_deadline_s=441),
        alerts=AlertSettings(site="home", confirm_hold_s=300, min_interval_s=0),
        messages=every_message({"ntfy": {"start": False}}),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(
            enabled=enabled,
            dry_run=False,
            kinds=(FindingKind.WEDGED,),
            speaker_service_url=SERVICE,
            wedged=WedgedRepairSettings(dry_run=not live),
        ),
    )
    return Rig(site=site, settings=settings)


def test_a_speaker_that_gets_stuck_between_two_passes_is_pressed_three_minutes_after_it_was_seen(
    tmp_path: Path,
) -> None:
    rig = _rig(tmp_path)
    rig.script[90] = lambda: rig.wedge(TARGET)
    rig.run(waits=4)
    assert rig.site.keys == []
    again = _rig(tmp_path / "again")
    again.script[90] = lambda: again.wedge(TARGET)
    again.run(waits=6)
    # First seen by the look at 120, so its three minutes end with the one at 300.
    assert again.site.keys == _press(TARGET)
    assert again.wedges()[TARGET.device_id].at == T0 + 300


def test_the_next_site_pass_judges_the_press_and_no_wedged_alert_is_sent(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.script[90] = lambda: rig.wedge(TARGET)
    sent = rig.run(waits=12).sent
    assert rig.wedges()[TARGET.device_id].result is WedgeResult.HELD
    bodies = "\n".join(message.body for message in sent)
    assert "POWER press at " in bodies
    assert "reports SETUP" not in bodies
    assert rig.site.keys == _press(TARGET)


def test_a_speaker_that_comes_back_stuck_from_an_outage_is_seen_by_the_next_look(tmp_path: Path) -> None:
    rig = _rig(tmp_path)

    def pull_the_plug() -> None:
        rig.site.speakers[TARGET.ip].reachable = False

    def plug_it_in() -> None:
        rig.site.speakers[TARGET.ip].reachable = True
        rig.wedge(TARGET)

    # Out over the site pass at 600, so the pass's own reading knows it only as not answering.
    rig.script = {580: pull_the_plug, 650: plug_it_in}
    rig.run(waits=16)
    assert rig.site.keys == _press(TARGET)
    assert rig.wedges()[TARGET.device_id].at == T0 + 660 + 180


def test_a_speaker_that_frees_itself_in_time_is_never_pressed(tmp_path: Path) -> None:
    rig = _rig(tmp_path)

    def free() -> None:
        rig.site.speakers[TARGET.ip].now_playing = _plays(TARGET, "STANDBY")

    rig.script = {50: lambda: rig.wedge(TARGET), 230: free}
    rig.run(waits=9)
    assert rig.site.keys == []
    assert rig.wedges() == {}


def test_two_stuck_speakers_are_pressed_one_look_apart(tmp_path: Path) -> None:
    rig = _rig(tmp_path)

    def wedge_both() -> None:
        rig.wedge(TARGET)
        rig.wedge(PEER)

    rig.script[50] = wedge_both
    rig.run(waits=6)
    pressed_at = sorted(record.at - T0 for record in rig.wedges().values())
    assert pressed_at == [240, 300]
    assert sorted(rig.site.keys) == sorted(_press(TARGET) + _press(PEER))


def test_a_press_the_checks_refuse_is_asked_for_once(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.script = {50: lambda: rig.wedge(TARGET), 310: lambda: rig.wedge(TARGET)}
    # Stuck again at once: its second press is inside the window of the first.
    rig.run(waits=9)
    assert rig.site.keys == _press(TARGET)
    # A look a minute, the first at the start, and one pass beside the looks at 0, 240 and 540.
    minutes = [MINUTE * n for n in range(10)]
    assert rig.opened == sorted([*minutes, 0, 240, 540])


def test_a_dry_run_looks_and_decides_but_sends_no_key(tmp_path: Path) -> None:
    rig = _rig(tmp_path, live=False)
    rig.script[50] = lambda: rig.wedge(TARGET)
    rig.run(waits=5)
    assert rig.site.keys == []
    assert rig.wedges()[TARGET.device_id].result is WedgeResult.DRY_RUN


def test_without_the_wedge_repair_the_loop_looks_at_nobody(tmp_path: Path) -> None:
    rig = _rig(tmp_path, enabled=False)
    rig.run(waits=2)
    assert rig.opened == [0, SITE_S, 2 * SITE_S]


def test_a_look_asks_each_speaker_for_its_id_and_what_it_plays_and_nothing_else(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    before: list[int] = []
    rig.script[60] = lambda: before.append(len(rig.site.requests))
    rig.run(waits=1)
    asked = rig.site.requests[before[0] :]
    speakers = [ip for ip in rig.site.speakers if any(f"//{ip}:" in request for request in asked)]
    assert TARGET.ip in speakers
    assert sorted(asked) == sorted(
        f"GET http://{ip}:8090/{path}" for ip in speakers for path in ("info", "now_playing")
    )


def test_a_look_that_fails_is_said_once_and_the_passes_go_on(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    rig = _rig(tmp_path)

    def broken() -> None:
        raise OSError("no more sockets")

    rig.script = {60: broken, 120: broken, 180: broken}
    with caplog.at_level(logging.WARNING, logger=LOOP_LOGGER):
        rig.run(waits=11)
    said = [record.getMessage() for record in caplog.records if "look for stuck speakers failed" in record.getMessage()]
    assert len(said) == 1
    assert "no more sockets" in said[0]
    store = rig.store()
    with store.lock():
        assert store.load().watch.last_pass_at == T0 + SITE_S


def test_a_look_that_hangs_is_ended_by_the_pass_deadline(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    armed: list[int] = []
    rig.script[60] = lambda: armed.append(rig.timers.running)
    rig.run(waits=1)
    assert armed == [1]
