"""A clock repair and a wedge press in one pass share the pass's repair budget.

The clock step runs first and spends part of ``repair.repair_budget_s``; the wedge step may then
press only on what the clock step left. Driven through ``run_pass`` with the real adapters, the
in-process site, the real state file and the production key presser: one speaker is wedged long
enough for its third pass to press, and its clock reads reset on that same pass, so the clock step
sets it (taking the seconds a test gives each ssh call) before the wedge step chooses.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    RepairSettings,
    StateSettings,
    WatchdogSettings,
    pass_config,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import SERVICE, TARGET, account_site, orion_rows, stored_body
from soundtouch_watchdog.adapters.memory.clock import RecordingClockSetter
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.clock_repair import ClockRepairPorts
from soundtouch_watchdog.application.watch_pass import PassKind, PassPorts, run_pass
from soundtouch_watchdog.application.wedge_repair import WedgePorts, press_reserve_s
from soundtouch_watchdog.domain.account_repair import latch_words
from soundtouch_watchdog.domain.clock_repair import ClockRepairResult
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import RefusalReason
from soundtouch_watchdog.domain.wedge_repair import WedgePolicy, WedgeResult

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from soundtouch_watchdog.application.ports import StateStore

NOW = 1_790_519_400
STEP_S = 600
#: The clock of a speaker that lost power: 2000-01-01.
RESET = 946_684_800
BUDGET_S = 150
SPEAKER_S = 30.0
WEDGE = WedgePolicy(enabled=True, dry_run=False, window_s=21_600, back_off_s=70, settle_s=5)
#: What the wedge step reserves before it presses: three reads, the press and both settles (130 s).
PRESS_S = press_reserve_s(read_budget_s=SPEAKER_S, press_budget_s=SPEAKER_S, settle_s=WEDGE.settle_s)
SETUP = f'<nowPlaying deviceID="{TARGET.device_id}" source="SETUP"/>'.encode()
STANDBY = f'<nowPlaying deviceID="{TARGET.device_id}" source="STANDBY"/>'.encode()
PRESS = [(TARGET.ip, "press", "POWER"), (TARGET.ip, "release", "POWER")]
STEP_LOGGER = "soundtouch_watchdog.application.watch_pass"


def _clock_body(epoch: int) -> bytes:
    return f'<?xml version="1.0"?><clockTime utcTime="{epoch}"/>'.encode()


@dataclass
class Rig:
    """The account site with its target wedged, the settings, and the clock every repair step is timed on."""

    site: FakeSite
    settings: WatchdogSettings
    monotonic: ManualMonotonic
    #: Seconds each ssh call of the clock step takes on ``monotonic``.
    clock_call_s: float
    now: int = NOW

    def store(self) -> StateStore:
        return state_store_opener(clock=FixedClock(NOW))(self.settings, create=True)

    def run(self, *, at: int) -> None:
        self.now = at
        opener = site_opener(transport=self.site.transport(), clock=FixedClock(at))
        setter = RecordingClockSetter(source_list=("ntp.example",), on_set=self._ntpd_ran)
        presser = HttpKeyPresser(timeout_s=8.0, budget_s=SPEAKER_S, transport=self.site.transport())
        ports = PassPorts(
            clock_repair=ClockRepairPorts(setter=setter, monotonic=self.monotonic),
            wedge_repair=WedgePorts(presser=presser, wait=lambda _s: None, monotonic=self.monotonic),
        )
        # The rig injects the wedge policy, so its kinds list wedged as a site with it live does.
        words = latch_words({*self.settings.repair.kinds, FindingKind.WEDGED})
        config = replace(pass_config(self.settings, notifiers=("email",)), wedge_repair=WEDGE, latch_words=words)
        with opener(self.settings) as access:
            run_pass(access, self.store(), kind=PassKind.SITE, config=config, ports=ports)

    def _ntpd_ran(self, ip: str, _source: str) -> None:
        # ntpd set the clock, and the ssh call took its time on the clock the budget is measured on.
        self.site.speakers[ip].clock_time = _clock_body(self.now)
        self.monotonic.advance(self.clock_call_s)

    def clock_result(self) -> ClockRepairResult:
        store = self.store()
        with store.lock():
            return store.load().clock_repairs[TARGET.device_id].result

    def wedge_result(self) -> WedgeResult | None:
        store = self.store()
        with store.lock():
            record = store.load().account_repairs.wedges.get(TARGET.device_id)
        return None if record is None else record.result


def _rig(tmp_path: Path, *, clock_call_s: float) -> Rig:
    site = account_site()
    site.stored.update(dict.fromkeys(site.stored, stored_body(orion_rows())))
    speaker = site.speakers[TARGET.ip]
    speaker.now_playing = SETUP
    speaker.after_press = (200, STANDBY)
    settings = WatchdogSettings(
        service_url=SERVICE,
        intervals=Intervals(site_pass_s=STEP_S, pass_deadline_s=441),
        alerts=AlertSettings(site="home", confirm_hold_s=300),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(enabled=True, dry_run=False, kinds=(FindingKind.CLOCK_RESET,), repair_budget_s=BUDGET_S),
    )
    return Rig(site=site, settings=settings, monotonic=ManualMonotonic(), clock_call_s=clock_call_s)


def _wedged_then_reset_on_the_pressing_pass(rig: Rig) -> None:
    # Two passes confirm the wedged alert (threshold 2, 300 s hold); the third may press, and on
    # that pass the same speaker's clock reads reset, so the clock step repairs it first.
    rig.run(at=NOW)
    rig.run(at=NOW + STEP_S)
    assert rig.site.keys == []
    rig.site.speakers[TARGET.ip].clock_time = _clock_body(RESET)
    rig.run(at=NOW + 2 * STEP_S)
    assert rig.clock_result() is ClockRepairResult.HELD


def test_a_wedge_step_after_a_clock_repair_presses_only_on_what_the_clock_step_left(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The whole budget covers the press; what the clock step leaves of it does not.
    clock_call_s = 40.0
    left_s = BUDGET_S - clock_call_s
    assert left_s < PRESS_S <= BUDGET_S
    rig = _rig(tmp_path, clock_call_s=clock_call_s)
    with caplog.at_level(logging.INFO, logger=STEP_LOGGER):
        _wedged_then_reset_on_the_pressing_pass(rig)
    assert rig.site.keys == []
    assert rig.wedge_result() is None
    no_time = f"wedge repair refused ({RefusalReason.NO_TIME.value}) for "
    refused = [r.getMessage() for r in caplog.records if r.getMessage().startswith(no_time)]
    assert refused == [
        f"{no_time}{TARGET.device_id}: the step needs {PRESS_S:g} s of the repair budget, {left_s:g} s are left"
    ]


def test_a_wedge_step_after_a_clock_repair_presses_when_what_is_left_covers_it(tmp_path: Path) -> None:
    # The control: the same pass presses once the clock step leaves enough for it.
    clock_call_s = 10.0
    assert BUDGET_S - clock_call_s >= PRESS_S
    rig = _rig(tmp_path, clock_call_s=clock_call_s)
    _wedged_then_reset_on_the_pressing_pass(rig)
    assert rig.site.keys == PRESS
    assert rig.wedge_result() is WedgeResult.PRESSED
