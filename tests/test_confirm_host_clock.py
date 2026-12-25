"""An alert's confirm hold through the serve loop while the host's clock is wrong for a while.

A hold is a length of time the fault has to stand, so what counts is the time that passed, not
what the host's clock says. The clock steps between two passes while the seconds go on: it falls
behind and is set right (a host that starts before its time is set), or it runs ahead and is
corrected. Each alert is timed by the seconds that passed since the fault was first seen.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import pytest
from message_levels import every_message

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    RepairSettings,
    StateSettings,
    Thresholds,
    WatchdogSettings,
    WedgedRepairSettings,
    pass_config,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import SERVICE, TARGET, account_site
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.confirm_clock import ConfirmClock
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.watch_pass import PassKind, PassPorts, run_pass
from soundtouch_watchdog.application.wedge_repair import WedgePorts
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.watch import AlertKey, KeyState

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping
    from pathlib import Path

    from soundtouch_watchdog.application.site import SiteAccess

NOW = 1_790_519_120
SITE_S = 300
HOLD_S = 1000
HOURS_5 = 5 * 3600
KEY = AlertKey(FindingKind.SERVICE_DOWN, "service")
OTHER = AlertKey(FindingKind.SHORT, TARGET.device_id)
_NO_START = every_message({"email": {"start": False}, "ntfy": {"start": False}})


def _no_exit(_code: int) -> None:
    raise AssertionError("a test reached the process exit")


@dataclass
class Rig:
    """A serve loop whose service is down from its first pass on, on a clock that steps before given passes."""

    settings: WatchdogSettings
    #: The pass (counted from 0) before which the wall clock steps, and by how many seconds.
    steps: Mapping[int, int]
    #: The passes (counted from 0) that fail once they opened the site.
    fails: frozenset[int] = frozenset()
    clock: FakeClock = field(default_factory=lambda: FakeClock(NOW))
    site: FakeSite = field(default_factory=FakeSite)
    passes: int = 0
    alerts_at: list[float] = field(default_factory=list[float])

    @contextmanager
    def open_site(self) -> Generator[SiteAccess]:
        self.clock.step(self.steps.get(self.passes, 0))
        self.passes += 1
        with site_opener(transport=self.site.transport(), clock=self.clock)(self.settings) as access:
            if self.passes - 1 in self.fails:
                raise RuntimeError("the pass could not go on")
            yield access

    def run(self, *, waits: int) -> None:
        self.site.service_up = False
        store = FileStateStore(state_file(self.settings.state), clock=self.clock, create=True)
        ntfy = SpyNotifier("ntfy", on_send=lambda _m: self.alerts_at.append(self.clock.monotonic()))
        ports = ServePorts(open_site=self.open_site, store=store, notifiers=(ntfy,), clock=self.clock)
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=self.clock.monotonic)
        seams = ServeSeams(deadline=deadline)
        ServeLoop(ports, serve_config(self.settings, notifiers=["ntfy"]), seams=seams).run(
            ClockedStop(self.clock, waits=waits)
        )


def _rig(tmp_path: Path, steps: Mapping[int, int], *, fails: frozenset[int] = frozenset()) -> Rig:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        intervals=Intervals(site_pass_s=SITE_S, station_pass_s=86_400, pass_deadline_s=200),
        thresholds=Thresholds(service_down=1),
        alerts=AlertSettings(site="home", confirm_hold_s=HOLD_S, min_interval_s=0),
        messages=_NO_START,
        state=StateSettings(directory=str(tmp_path / "state")),
    )
    return Rig(settings=settings, steps=steps, fails=fails)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "steps",
    [
        pytest.param({}, id="a right clock"),
        pytest.param({0: -HOURS_5, 1: HOURS_5}, id="behind while the fault was new"),
        pytest.param({1: -HOURS_5, 2: HOURS_5}, id="behind for the second pass"),
        pytest.param({1: -120, 2: 120}, id="behind by less than a hold"),
        pytest.param({0: HOURS_5, 1: -HOURS_5}, id="ahead while the fault was new"),
        pytest.param({1: HOURS_5, 2: -HOURS_5}, id="ahead for the second pass"),
        pytest.param({1: -HOURS_5, 2: -HOURS_5, 3: 2 * HOURS_5}, id="behind in two steps"),
    ],
)
def test_an_alert_is_confirmed_once_its_hold_has_passed_whatever_the_clock_did(
    tmp_path: Path, steps: dict[int, int]
) -> None:
    rig = _rig(tmp_path, steps)
    rig.run(waits=9)
    # One pass later at most: a recheck planned on the clock that was corrected since runs with the next pass.
    assert len(rig.alerts_at) == 1
    assert HOLD_S <= rig.alerts_at[0] <= HOLD_S + SITE_S


@pytest.mark.os_agnostic
def test_a_pass_that_failed_after_the_clock_was_set_right_does_not_end_the_hold(tmp_path: Path) -> None:
    rig = _rig(tmp_path, {0: -HOURS_5, 1: HOURS_5}, fails=frozenset({1, 2}))
    rig.run(waits=9)
    assert len(rig.alerts_at) == 1
    assert HOLD_S <= rig.alerts_at[0] <= HOLD_S + SITE_S


@pytest.mark.os_agnostic
def test_a_first_press_waits_the_whole_hold_after_a_clock_that_was_behind(tmp_path: Path) -> None:
    site = account_site()
    site.speakers[TARGET.ip].now_playing = f'<nowPlaying deviceID="{TARGET.device_id}" source="SETUP"/>'.encode()
    standby = f'<nowPlaying deviceID="{TARGET.device_id}" source="STANDBY"/>'.encode()
    site.speakers[TARGET.ip].after_press = (200, standby)
    settings = WatchdogSettings(
        service_url=SERVICE,
        intervals=Intervals(site_pass_s=650, pass_deadline_s=579),
        thresholds=Thresholds(wedged=1),
        alerts=AlertSettings(site="home", confirm_hold_s=HOLD_S, min_interval_s=0),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(
            enabled=True,
            dry_run=False,
            kinds=(FindingKind.WEDGED,),
            repair_budget_s=383,
            wedged=WedgedRepairSettings(dry_run=False),
        ),
    )
    clock = FakeClock(NOW - HOURS_5)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    presser = HttpKeyPresser(timeout_s=8.0, budget_s=30.0, transport=site.transport())
    ports = PassPorts(
        wedge_repair=WedgePorts(presser=presser, wait=lambda _s: None, monotonic=ManualMonotonic()),
        confirm_clock=ConfirmClock(clock.monotonic),
    )
    pressed_at: list[float] = []
    for number in range(8):
        if number == 1:
            clock.step(HOURS_5)
        with site_opener(transport=site.transport(), clock=clock)(settings) as access:
            config = pass_config(settings, notifiers=("email",))
            run_pass(access, store, kind=PassKind.SITE, config=config, ports=ports)
        if site.keys and not pressed_at:
            pressed_at.append(clock.monotonic())
        clock.advance(SITE_S)
    # The first pass once the hold is over.
    assert pressed_at == [4 * SITE_S]


def _held(confirm_at: int | None) -> KeyState:
    return KeyState(streak=1, first_seen_at=NOW, last_seen_at=NOW, subject_name="x", detail="y", confirm_at=confirm_at)


@pytest.mark.os_agnostic
def test_a_hold_is_left_as_it_was_stored_while_both_clocks_agree() -> None:
    monotonic = ManualMonotonic(10.9)
    clock = ConfirmClock(monotonic)
    keys = {KEY: _held(NOW + HOLD_S)}
    clock.remember(clock.restated(keys, now=NOW), now=NOW)
    # The wall clock's whole seconds are up to one second off the time that passed.
    monotonic.advance(59.1)
    assert clock.restated(keys, now=NOW + 60) == keys
    assert clock.restated(keys, now=NOW + 58) == keys


@pytest.mark.os_agnostic
def test_a_restated_hold_ends_when_what_was_left_of_it_has_passed() -> None:
    monotonic = ManualMonotonic()
    clock = ConfirmClock(monotonic)
    keys = {KEY: _held(NOW + HOLD_S)}
    clock.restated(keys, now=NOW)
    clock.remember(keys, now=NOW)
    monotonic.advance(60)
    stepped = NOW + HOURS_5
    assert clock.restated(keys, now=stepped)[KEY].confirm_at == stepped + HOLD_S - 60
    # Asked again without a pass completed in between, the answer is the same: nothing is moved twice.
    assert clock.restated(clock.restated(keys, now=stepped), now=stepped)[KEY].confirm_at == stepped + HOLD_S - 60


@pytest.mark.os_agnostic
@pytest.mark.parametrize("step", [3, -3])
def test_a_clock_set_by_a_few_seconds_moves_the_hold_too(step: int) -> None:
    monotonic = ManualMonotonic()
    clock = ConfirmClock(monotonic)
    keys = {KEY: _held(NOW + HOLD_S)}
    clock.restated(keys, now=NOW)
    clock.remember(keys, now=NOW)
    assert clock.restated(keys, now=NOW + step)[KEY].confirm_at == NOW + step + HOLD_S


@pytest.mark.os_agnostic
def test_a_part_of_a_second_left_of_a_hold_is_waited_out() -> None:
    monotonic = ManualMonotonic()
    clock = ConfirmClock(monotonic)
    keys = {KEY: _held(NOW + HOLD_S)}
    clock.restated(keys, now=NOW)
    clock.remember(keys, now=NOW)
    monotonic.advance(HOLD_S - 0.5)
    stepped = NOW + HOURS_5
    assert clock.restated(keys, now=stepped)[KEY].confirm_at == stepped + 1


@pytest.mark.os_agnostic
def test_the_time_a_pass_takes_is_not_added_to_the_hold() -> None:
    monotonic = ManualMonotonic()
    clock = ConfirmClock(monotonic)
    keys = {KEY: _held(NOW + HOLD_S)}
    clock.restated(keys, now=NOW)
    monotonic.advance(40)
    clock.remember(keys, now=NOW)
    monotonic.advance(60)
    stepped = NOW + HOURS_5
    assert clock.restated(keys, now=stepped)[KEY].confirm_at == stepped + HOLD_S - 100


@pytest.mark.os_agnostic
def test_only_a_hold_this_process_saw_is_restated() -> None:
    clock = ConfirmClock(ManualMonotonic())
    keys = {KEY: _held(NOW + HOLD_S), OTHER: _held(None)}
    assert clock.restated(keys, now=NOW + HOURS_5) == keys
    clock.remember(keys, now=NOW)
    later = {KEY: replace(keys[KEY], confirm_at=None), OTHER: _held(NOW + HOLD_S)}
    assert clock.restated(later, now=NOW + HOURS_5) == later


@pytest.mark.os_agnostic
def test_a_hold_that_is_over_is_forgotten() -> None:
    monotonic = ManualMonotonic()
    clock = ConfirmClock(monotonic)
    clock.restated({}, now=NOW)
    clock.remember({KEY: _held(NOW + HOLD_S)}, now=NOW)
    clock.restated({}, now=NOW)
    clock.remember({KEY: _held(None)}, now=NOW)
    armed_anew = {KEY: _held(NOW + HOURS_5)}
    assert clock.restated(armed_anew, now=NOW) == armed_anew
