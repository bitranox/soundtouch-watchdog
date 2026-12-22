"""Preset repairs and POWER presses through ``run_pass`` while the host's clock is wrong for a while.

Every pass runs against the real state file, opened anew as a restarted service opens it, with an
adopt, a store and a press all live. The clock each pass reads is given as an offset from the
first repair's own time. A clock is wrong in one of two directions, which one reading cannot tell
apart: it ran ahead when the repair was made and was corrected since, or it is behind just now (a
host that starts before its time is set). Neither may bring a second repair inside the window, and
neither may hold an account or a speaker for a second window.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import (
    AccountRepairSettings,
    AlertSettings,
    Intervals,
    RepairSettings,
    ShortRepairSettings,
    StateSettings,
    WatchdogSettings,
    WedgedRepairSettings,
    pass_config,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    PEER,
    SERVICE,
    SIX,
    TARGET,
    account_site,
    orion_rows,
    presets_body,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.adapters.speaker.preset_storer import HttpPresetStorer
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.account_repair import AccountRepairPorts
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, PassPorts, run_pass
from soundtouch_watchdog.application.wedge_repair import WedgePorts
from soundtouch_watchdog.composition import writer_for
from soundtouch_watchdog.domain.account_report import mark_account_reported
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.wedge_report import mark_wedge_reported

if TYPE_CHECKING:
    from collections.abc import Container, Iterable
    from pathlib import Path

    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.domain.account_repair import AccountRepairs

NOW = 1_790_519_400
STEP_S = 600
WINDOW_S = 21_600
HOLD_S = 300
WHOLE = stored_body(orion_rows())
SETUP = f'<nowPlaying deviceID="{TARGET.device_id}" source="SETUP"/>'.encode()
STANDBY = f'<nowPlaying deviceID="{TARGET.device_id}" source="STANDBY"/>'.encode()
ADOPT, STORE, PRESS = FindingKind.ACCOUNT_SHORT, FindingKind.SHORT, FindingKind.WEDGED
KINDS = pytest.mark.parametrize("kind", [ADOPT, STORE, PRESS], ids=["adopt", "store", "press"])


def _settings(tmp_path: Path) -> WatchdogSettings:
    return WatchdogSettings(
        service_url=SERVICE,
        # Room for a press and a store of all six buttons, as the settings demand of a site with both live.
        intervals=Intervals(site_pass_s=650, pass_deadline_s=579),
        # No cooldown and no floor: only the repair's own rules hold a second repair back.
        alerts=AlertSettings(site="home", confirm_hold_s=HOLD_S, cooldown_s=0, min_interval_s=0),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(
            enabled=True,
            dry_run=False,
            kinds=(ADOPT, STORE, PRESS),
            window_s=WINDOW_S,
            speaker_service_url=SERVICE,
            repair_budget_s=383,
            account=AccountRepairSettings(dry_run=False),
            short=ShortRepairSettings(dry_run=False),
            wedged=WedgedRepairSettings(dry_run=False),
        ),
    )


@dataclass
class Rig:
    """The account site, its target faulty by ``kind`` when told so, and passes at any clock reading."""

    kind: FindingKind
    site: FakeSite
    settings: WatchdogSettings

    def store(self) -> StateStore:
        return state_store_opener(clock=FixedClock(NOW))(self.settings, create=True)

    def repairs(self) -> AccountRepairs:
        store = self.store()
        with store.lock():
            return store.load().account_repairs

    def fault(self, *, stands: bool) -> None:
        if self.kind is PRESS:
            self.site.speakers[TARGET.ip].now_playing = SETUP if stands else STANDBY
        else:
            self.lose(*((3,) if stands else ()))

    def lose(self, *slots: int) -> None:
        """These buttons are missing, for an adopt in the service's copy, for a store on the speaker."""
        if self.kind is ADOPT:
            self.site.stored.update(dict.fromkeys(self.site.stored, stored_body(orion_rows(*slots))))
        else:
            self.site.speakers[TARGET.ip].presets = presets_body(tuple(p for p in SIX if p.slot not in slots))

    @property
    def made(self) -> int:
        """How many repairs of the kind were made."""
        writes = {ADOPT: self.site.adopted, STORE: self.site.stored_presets, PRESS: self.site.keys[::2]}
        return len(writes[self.kind])

    def run(self, *, at: int) -> PassOutcome:
        """One pass whose reports are delivered at once, so that an owed one never holds a repair back."""
        outcome = self._pass(at)
        store = self.store()
        with store.lock():
            state = store.load()
            repairs = mark_account_reported(state.account_repairs, [r.key for r in outcome.account_reports])
            repairs = mark_wedge_reported(repairs, [r.key for r in outcome.wedge_reports])
            store.save(replace(state, account_repairs=repairs))
        return outcome

    def _pass(self, at: int) -> PassOutcome:
        transport = self.site.transport()
        writer = writer_for(self.settings, transport=transport)
        assert writer is not None
        storer = HttpPresetStorer(timeout_s=8.0, budget_s=30.0, transport=transport)
        presser = HttpKeyPresser(timeout_s=8.0, budget_s=30.0, transport=transport)
        ports = PassPorts(
            account_repair=AccountRepairPorts(writer=writer, wait=_no_wait, monotonic=ManualMonotonic(), storer=storer),
            wedge_repair=WedgePorts(presser=presser, wait=_no_wait, monotonic=ManualMonotonic()),
        )
        with site_opener(transport=transport, clock=FixedClock(at))(self.settings) as access:
            config = pass_config(self.settings, notifiers=("email",))
            return run_pass(access, self.store(), kind=PassKind.SITE, config=config, ports=ports)


def _no_wait(_seconds: float) -> None:
    return


def _rig(tmp_path: Path, kind: FindingKind) -> Rig:
    site = account_site()
    site.stored.update(dict.fromkeys(site.stored, WHOLE))
    site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    site.store_answers(TARGET.ip, presets={TARGET.ip: presets_body()})
    site.speakers[TARGET.ip].after_press = (200, STANDBY)
    rig = Rig(kind=kind, site=site, settings=_settings(tmp_path))
    # The whole account, read once: every last-known-good, and every button seen held.
    rig.fault(stands=False)
    rig.run(at=NOW - STEP_S)
    return rig


def _repairs_at(rig: Rig, offsets: Iterable[int], *, healthy: Container[int] = ()) -> list[int]:
    """The offsets from ``NOW`` whose pass repaired; the fault stands on every pass not in ``healthy``."""
    repaired: list[int] = []
    for offset in offsets:
        rig.fault(stands=offset not in healthy)
        made = rig.made
        rig.run(at=NOW + offset)
        repaired.extend([offset] * (rig.made - made))
    return repaired


def _repaired(rig: Rig) -> int:
    """Make the first repair; the offset of its pass, which every case counts from."""
    first = next(offset for offset in (0, STEP_S, 2 * STEP_S) if _repairs_at(rig, (offset,)))
    assert rig.made == 1
    return first


def _dense(start: int, end: int) -> tuple[int, ...]:
    return tuple(range(start, end + 1, STEP_S))


#: Behind by less than a window, and by more than any hold or window of this test.
_BEHIND = -5 * 3600
_FAR = -10 * WINDOW_S
#: What the host's clock reads on each pass after the repair, and on which one the next repair comes.
_CLOCKS = {
    "right": (_dense(STEP_S, WINDOW_S), WINDOW_S),
    "behind for one pass": ((_BEHIND, *_dense(STEP_S, WINDOW_S)), WINDOW_S),
    "behind for some passes": ((*_dense(_BEHIND, _BEHIND + 3000), *_dense(4200, WINDOW_S)), WINDOW_S),
    "behind twice": ((_BEHIND, *_dense(600, 6000), _BEHIND, *_dense(6600, WINDOW_S)), WINDOW_S),
    "behind for longer than the window": (_dense(_FAR, _FAR + WINDOW_S), _FAR + WINDOW_S),
    "falling back further": ((-600, *_dense(_FAR, _FAR + WINDOW_S)), _FAR + WINDOW_S),
    # The limit of a wall clock: walked past the repair's own time while still behind, then set
    # right, the repair looks older than it is by what the clock was behind, less one pass gap.
    "behind past the repair's own time, then corrected": (
        (*_dense(-1800, 1200), *_dense(3600, WINDOW_S - 1200)),
        WINDOW_S - 1200,
    ),
    "ahead by days, then corrected": (_dense(_FAR, _FAR + WINDOW_S), _FAR + WINDOW_S),
    # The clock walks to the repair's own time inside the hold, which ends one pass gap late.
    "ahead by three hours, then corrected": (_dense(-10_800, WINDOW_S - 10_200), WINDOW_S - 10_200),
}


@KINDS
@pytest.mark.parametrize(("offsets", "due"), list(_CLOCKS.values()), ids=list(_CLOCKS))
def test_a_wrong_host_clock_gives_one_repair_per_window(
    tmp_path: Path, kind: FindingKind, offsets: tuple[int, ...], due: int
) -> None:
    rig = _rig(tmp_path, kind)
    first = _repaired(rig)
    passes = [first + offset for offset in offsets]
    # Read healthy on the next three passes: the repair is judged to have held, so it latches nothing.
    assert _repairs_at(rig, passes, healthy=passes[:3]) == [first + due]


@KINDS
def test_a_clock_that_reaches_the_repair_s_own_time_starts_no_second_hold(tmp_path: Path, kind: FindingKind) -> None:
    # The clock ran ahead by one and a half windows. Healthy until it reads the repair's time again,
    # long after the hold ended: the new fault then waits for its confirmation alone.
    rig = _rig(tmp_path, kind)
    first = _repaired(rig)
    passes = [first + offset for offset in _dense(-3 * WINDOW_S // 2, 1800)]
    healthy = [at for at in passes if at < first]
    again = _repairs_at(rig, passes, healthy=healthy)
    assert again
    assert again[0] - first <= 1200


@pytest.mark.parametrize("kind", [ADOPT, STORE], ids=["adopt", "store"])
@pytest.mark.parametrize(
    ("clocks", "due"),
    [
        ((0, 60, 120, 180, 240, 300), 300),
        ((0, 60 + _BEHIND, 120, 180, 240, 300), 300),
        ((0, _BEHIND, 60 + _BEHIND, 180, 240, 300), 300),
        # Ahead when the fault was first seen: its wait is counted from the correction.
        ((36_000, 60, 120, 180, 240, 300, 360), 360),
        # The clock crosses the time first seen on the way: later by the gap between two passes at most.
        ((200, 60, 120, 180, 240, 300, 360, 420), 420),
    ],
    ids=["right", "behind for one pass", "behind for two passes", "ahead by hours", "ahead by minutes"],
)
def test_a_wrong_host_clock_never_shortens_a_young_fault_s_wait(
    tmp_path: Path, kind: FindingKind, clocks: tuple[int, ...], due: int
) -> None:
    # The quiet period (180 s) and each button's confirm hold (300 s) before a first repair.
    assert _repairs_at(_rig(tmp_path, kind), clocks) == [due]


@pytest.mark.parametrize("kind", [ADOPT, STORE], ids=["adopt", "store"])
@pytest.mark.parametrize("back_to", [340, 300, 100], ids=["right", "back by 40 s", "back by 240 s"])
def test_a_button_lost_beside_one_dated_ahead_waits_its_own_hold(
    tmp_path: Path, kind: FindingKind, back_to: int
) -> None:
    # Button 3 was lost while the clock was ten hours ahead, so its wait counts from 60. Button 5 is
    # lost at 340, and the clock then steps back below that: its wait is its own, never button 3's.
    rig = _rig(tmp_path, kind)
    rig.lose(3)
    for clock in (36_000, 60, 120, 180, 240):
        rig.run(at=NOW + clock)
    rig.lose(3, 5)
    made: list[int] = []
    for clock in (340, back_to, *range(400, 701, 60)):
        before = rig.made
        rig.run(at=NOW + clock)
        made.extend([clock] * (rig.made - before))
    assert made == [640, 640]


@KINDS
def test_a_repair_keeps_its_own_time_while_the_clock_is_behind_it(tmp_path: Path, kind: FindingKind) -> None:
    # The time names the repair in its report: moved, a delivery would settle a repair that is no more.
    rig = _rig(tmp_path, kind)
    first = _repaired(rig)
    rig.fault(stands=False)
    rig.run(at=NOW + first + _BEHIND)
    repairs = rig.repairs()
    (record,) = (*repairs.records.values(), *repairs.wedges.values())
    assert record.at == NOW + first
