"""The short repair inside a watched pass: the real adapters, the in-process site and the real state file.

Every pass runs through ``run_pass`` with the ``FakeSite``, a fixed clock per pass, the file state
store in ``tmp_path``, the production writer and storer. The pass's account repair policy is built
from the settings with ``short`` listed and its own dry run off, as a site with it live runs: the
config that lists it is another task's. A first pass over the whole account takes every
last-known-good and the presence; then a button goes. The first pass after the loss arms the
confirm hold; the pass one hold later confirms the fault and stores.

Covered here (design 6.3): cause (a) end to end and judged by the next regular pass; two speakers
short of one button, whose store the share does not pass on, judged held and the other stored once
the window ends; a loss on both sides restored from the peers' copy row; the delete's own
transient, a peer losing the button between the pass's read and the re-read, which stores
nothing; the presence kept only while short is listed; a POWER press on the same pass, which
leaves the short to a later pass; and the 09-20 shape end to end: the target emptied while its
peers took a new order, wedged, pressed, then restored from the peers' new order on a later pass.
A rollback
after a dry store: once the store's report was sent and its window is over, a pass with ``short``
taken out saves a file the builds before the short repair read.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

import httpx2
import pydantic_core
import pytest
from pydantic import BaseModel, ValidationError

from soundtouch_watchdog.adapters.aftertouch.client import ServiceCallLimits
from soundtouch_watchdog.adapters.aftertouch.repair_writer import HttpRepairWriter
from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    RepairSettings,
    StateSettings,
    WatchdogSettings,
    pass_config,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    PEER,
    SERVICE,
    SIX,
    STREAMS,
    TARGET,
    account_site,
    orion_preset,
    orion_row,
    orion_rows,
    presets_body,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.adapters.speaker.preset_storer import HttpPresetStorer, preset_body
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.account_repair import AccountRepairPorts
from soundtouch_watchdog.application.watch_pass import PassConfig, PassKind, PassOutcome, PassPorts, run_pass
from soundtouch_watchdog.application.wedge_repair import WedgePorts
from soundtouch_watchdog.domain.account_repair import AccountRepairs, latch_words
from soundtouch_watchdog.domain.account_report import mark_account_reported
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.presence import SlotHeld
from soundtouch_watchdog.domain.repair_types import RepairAction, RepairResult, RepairWrite
from soundtouch_watchdog.domain.watch import AlertKey
from soundtouch_watchdog.domain.wedge_repair import WedgePolicy, WedgeResult

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.domain.readings import Preset

NOW = 1_790_519_400
HOLD_S = 300
STEP_S = 600
FULL = orion_rows()
WHOLE = stored_body(FULL)
KEY = AlertKey(FindingKind.SHORT, TARGET.device_id)
STEP_LOGGER = "soundtouch_watchdog.application.watch_pass"
SETUP = f'<nowPlaying deviceID="{TARGET.device_id}" source="SETUP"/>'.encode()
STANDBY = f'<nowPlaying deviceID="{TARGET.device_id}" source="STANDBY"/>'.encode()
WEDGE = WedgePolicy(enabled=True, dry_run=False, window_s=21_600, back_off_s=70, settle_s=5)
PRESS = [(TARGET.ip, "press", "POWER"), (TARGET.ip, "release", "POWER")]
#: The account's six stations one button on: what the peers hold after the owner re-ordered them.
NEW_ORDER = (*STREAMS[1:], STREAMS[0])
REORDERED = tuple(orion_preset(slot, stream) for slot, stream in enumerate(NEW_ORDER, start=1))
REORDERED_ROWS = tuple(orion_row(slot, stream) for slot, stream in enumerate(NEW_ORDER, start=1))


def _without(*slots: int) -> tuple[Preset, ...]:
    return tuple(p for p in SIX if p.slot not in slots)


@dataclass
class Rig:
    """The account site with every copy whole, its settings, whether short is listed, and the waits."""

    site: FakeSite
    settings: WatchdogSettings
    shorts: bool = True
    short_dry: bool = False
    enabled: bool = True
    wedge: WedgePolicy | None = None
    waited: list[float] = field(default_factory=list[float])

    def store(self) -> StateStore:
        return state_store_opener(clock=FixedClock(NOW))(self.settings, create=True)

    def config(self) -> PassConfig:
        config = pass_config(self.settings, notifiers=("email",))
        policy = config.account_repair.policy
        plan = policy.plan
        assert plan is not None
        kinds = frozenset({*plan.kinds, FindingKind.SHORT}) if self.shorts else plan.kinds
        policy = replace(
            policy,
            enabled=self.enabled,
            plan=replace(plan, kinds=kinds),
            short_dry_run=self.short_dry or not self.shorts,
        )
        config = replace(config, account_repair=replace(config.account_repair, policy=policy))
        if self.wedge is not None:
            words = latch_words({*kinds, FindingKind.WEDGED})
            config = replace(config, wedge_repair=self.wedge, latch_words=words)
        return config

    def run(self, *, at: int, transport: httpx2.MockTransport | None = None) -> PassOutcome:
        opener = site_opener(transport=transport or self.site.transport(), clock=FixedClock(at))
        # The account repair stays dry, so the composition builds it no writer; the ports still need one.
        limits = ServiceCallLimits(budget_s=30.0, max_body_bytes=65_536)
        writer = HttpRepairWriter(SERVICE, timeout_s=5.0, limits=limits, transport=self.site.transport())
        storer = HttpPresetStorer(timeout_s=8.0, budget_s=30.0, transport=self.site.transport())
        ports = AccountRepairPorts(writer=writer, wait=self.waited.append, monotonic=ManualMonotonic(), storer=storer)
        presser = HttpKeyPresser(timeout_s=8.0, budget_s=30.0, transport=self.site.transport())
        wedge = WedgePorts(presser=presser, wait=self.waited.append, monotonic=ManualMonotonic())
        with opener(self.settings) as access:
            return run_pass(
                access,
                self.store(),
                kind=PassKind.SITE,
                config=self.config(),
                ports=PassPorts(account_repair=ports, wedge_repair=wedge),
            )

    def repairs(self) -> AccountRepairs:
        store = self.store()
        with store.lock():
            return store.load().account_repairs

    def save(self, repairs: AccountRepairs) -> None:
        store = self.store()
        with store.lock():
            store.save(replace(store.load(), account_repairs=repairs))

    def saved(self) -> dict[str, Any]:
        saved: dict[str, Any] = pydantic_core.from_json(self.store().path.read_bytes())
        return saved


def _rig(tmp_path: Path, *, shorts: bool = True, peer_had: tuple[Preset, ...] = SIX) -> Rig:
    site = account_site()
    site.stored.update(dict.fromkeys(site.stored, WHOLE))
    site.speakers[PEER.ip].presets = presets_body(peer_had)
    settings = WatchdogSettings(
        service_url=SERVICE,
        # A store of all six buttons fits: 252.5 s at the default timeouts, so 253 s and its deadline.
        intervals=Intervals(site_pass_s=STEP_S, pass_deadline_s=450),
        alerts=AlertSettings(site="home", confirm_hold_s=HOLD_S),
        state=StateSettings(directory=str(tmp_path / "state")),
        # The account repair itself stays dry: only the short repair's own flag is turned off.
        repair=RepairSettings(enabled=True, dry_run=False, speaker_service_url=SERVICE, repair_budget_s=253),
    )
    rig = Rig(site=site, settings=settings, shorts=shorts)
    # The whole account, read once: every last-known-good, and the presence with every button held.
    rig.run(at=NOW - STEP_S)
    return rig


def _confirmed(rig: Rig, *, transport: httpx2.MockTransport | None = None) -> PassOutcome:
    first = rig.run(at=NOW)
    assert KEY not in first.folded.alerts
    assert rig.site.stored_presets == []
    return rig.run(at=NOW + HOLD_S, transport=transport)


def test_a_button_the_own_copy_still_holds_is_stored_and_judged_by_the_next_regular_pass(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.site.speakers[TARGET.ip].presets = presets_body(_without(3))
    rig.site.store_answers(TARGET.ip, presets={TARGET.ip: presets_body()})
    stored = _confirmed(rig)
    assert rig.site.stored_presets == [(TARGET.ip, 3)]
    assert rig.site.adopted == []
    record = rig.repairs().records[ACCOUNT]
    assert (record.kind, record.result, record.holds_alert) == (FindingKind.SHORT, RepairResult.NOT_VERIFIED, True)
    assert KEY not in stored.folded.alerts
    rig.run(at=NOW + HOLD_S + STEP_S)
    assert rig.repairs().records[ACCOUNT].result is RepairResult.HELD


def test_a_button_lost_on_both_sides_is_restored_from_the_peers_copy_row(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    held = rig.repairs().presence[TARGET.device_id].last_held
    assert held[3] == SlotHeld(NOW - STEP_S, True)
    rig.site.speakers[TARGET.ip].presets = presets_body(_without(3))
    rig.site.stored[TARGET.ip] = stored_body(orion_rows(3))
    _confirmed(rig)
    assert rig.site.stored_presets == [(TARGET.ip, 3)]
    assert rig.repairs().records[ACCOUNT].kind is FindingKind.SHORT
    row = FULL[2]
    assert rig.site.store_bodies == [preset_body(RepairWrite(RepairAction.STORE, TARGET, 3, row.location, row.name))]


def test_two_speakers_short_of_one_button_a_store_the_share_does_not_pass_on_holds_and_the_other_is_stored_later(
    tmp_path: Path,
) -> None:
    # Both lost button 3 while every copy holds it. Whether the share passes a stored preset on to
    # a speaker that lacked the button is not known; here it does not. The store put its own
    # speaker right and holds; the other stays short and gets its own store once the window ends.
    rig = _rig(tmp_path)
    for speaker in (TARGET, PEER):
        rig.site.speakers[speaker.ip].presets = presets_body(_without(3))
        rig.site.store_answers(speaker.ip, presets={speaker.ip: presets_body()})
    _confirmed(rig)
    assert len(rig.site.stored_presets) == 1
    first_ip, slot = rig.site.stored_presets[0]
    assert slot == 3
    judged = rig.run(at=NOW + HOLD_S + STEP_S)
    repairs = rig.repairs()
    record = repairs.records[ACCOUNT]
    assert (record.result, repairs.latch) == (RepairResult.HELD, None)
    # The pass's message carried the report: its delivery marks it, as serve marks it.
    rig.save(mark_account_reported(repairs, [report.key for report in judged.account_reports]))
    window_s = rig.config().account_repair.policy.window_s
    rig.run(at=record.at + window_s)
    other_ip = PEER.ip if first_ip == TARGET.ip else TARGET.ip
    assert rig.site.stored_presets == [(first_ip, 3), (other_ip, 3)]
    assert rig.repairs().records[ACCOUNT].kind is FindingKind.SHORT


def test_a_short_whose_peer_held_another_set_is_alerted_with_why_it_was_not_stored(tmp_path: Path) -> None:
    # When the target last held button 3 the peer lacked button 5: the sets differed, so the
    # peers' rows are no evidence of what the target held, and the short stays alert-only.
    rig = _rig(tmp_path, peer_had=_without(5))
    rig.site.speakers[PEER.ip].presets = presets_body()
    rig.site.speakers[TARGET.ip].presets = presets_body(_without(3))
    rig.site.stored[TARGET.ip] = stored_body(orion_rows(3))
    confirmed = _confirmed(rig)
    assert rig.site.stored_presets == []
    assert KEY in confirmed.folded.alerts
    message = confirmed.routed["email"].message
    assert message is not None
    assert "not repaired (set-differed)" in message.body


def test_a_peer_losing_the_button_between_the_read_and_the_re_read_stores_nothing(tmp_path: Path) -> None:
    # The delete's own transient: the peer still held it when the pass read it, not at the re-read.
    rig = _rig(tmp_path)
    rig.site.speakers[TARGET.ip].presets = presets_body(_without(3))
    rig.site.stored[TARGET.ip] = stored_body(orion_rows(3))
    inner = rig.site.transport()
    reads = {"peer": 0}

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == PEER.ip and request.url.path == "/presets":
            reads["peer"] += 1
            if reads["peer"] == 2:
                rig.site.speakers[PEER.ip].presets = presets_body(_without(3))
        return inner.handle_request(request)

    _confirmed(rig, transport=httpx2.MockTransport(handle))
    assert reads["peer"] == 2
    assert rig.site.stored_presets == []
    assert ACCOUNT not in rig.repairs().records


def test_the_presence_is_kept_only_while_short_is_listed(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    assert set(rig.repairs().presence) == {TARGET.device_id, PEER.device_id}
    rig.shorts = False
    rig.run(at=NOW)
    assert rig.repairs().presence == {}


def test_the_presence_is_kept_only_while_repair_is_on(tmp_path: Path) -> None:
    # short still listed, but repair switched off: no store can follow, so nothing is kept for one.
    rig = _rig(tmp_path)
    rig.enabled = False
    rig.run(at=NOW)
    assert rig.repairs().presence == {}


def test_a_pass_that_pressed_power_leaves_the_short_to_a_later_pass(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(tmp_path)
    rig.wedge = WEDGE
    target = rig.site.speakers[TARGET.ip]
    target.now_playing = SETUP
    target.after_press = (200, STANDBY)
    rig.site.speakers[PEER.ip].presets = presets_body(_without(3))
    caplog.set_level(logging.INFO, logger=STEP_LOGGER)
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    assert rig.site.keys
    assert rig.site.stored_presets == []
    refused = [r.getMessage() for r in caplog.records if "account repair refused (one-per-pass)" in r.getMessage()]
    assert refused == [
        f"account repair refused (one-per-pass) for {PEER.device_id}: "
        f"one repair per pass: {TARGET.name} was pressed POWER on this one"
    ]


def test_the_09_20_shape_a_wedged_target_emptied_while_its_peers_re_ordered_is_pressed_then_restored(
    tmp_path: Path,
) -> None:
    # Pass H (the rig's first) read all six held alike on both speakers. In one step the peer took
    # a new order on its speaker and in its copy, and the target lost every button on both sides
    # and wedged in setup. A POWER press wakes it to standby; the peers answered on every pass.
    rig = _rig(tmp_path)
    rig.wedge = WEDGE
    held_at = NOW - STEP_S
    at_h = {slot: SlotHeld(held_at, True) for slot in range(1, 7)}
    assert rig.repairs().presence[TARGET.device_id].last_held == at_h
    rig.site.speakers[PEER.ip].presets = presets_body(REORDERED)
    rig.site.stored[PEER.ip] = stored_body(REORDERED_ROWS)
    target = rig.site.speakers[TARGET.ip]
    target.presets = presets_body(())
    rig.site.stored[TARGET.ip] = stored_body(())
    target.now_playing = SETUP
    target.after_press = (200, STANDBY)
    rig.site.store_answers(
        TARGET.ip, presets={TARGET.ip: presets_body(REORDERED)}, stored={TARGET.ip: stored_body(REORDERED_ROWS)}
    )
    # Wedged twice, then pressed; the wedged reads never moved the target's last pass.
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    assert rig.site.keys == PRESS
    assert rig.site.stored_presets == []
    assert rig.repairs().presence[TARGET.device_id].last_held == at_h
    # Judged held in standby, latching nothing; the short is first seen there, so not stored yet.
    rig.run(at=NOW + 3 * STEP_S)
    repairs = rig.repairs()
    assert (repairs.wedges[TARGET.device_id].result, repairs.latch) == (WedgeResult.HELD, None)
    assert rig.site.stored_presets == []
    # One confirm hold later: every button stored from the peers' new order, then judged held.
    rig.run(at=NOW + 4 * STEP_S)
    assert rig.site.stored_presets == [(TARGET.ip, slot) for slot in range(1, 7)]
    assert rig.site.store_bodies == [
        preset_body(RepairWrite(RepairAction.STORE, TARGET, row.slot, row.location, row.name)) for row in REORDERED_ROWS
    ]
    record = rig.repairs().records[ACCOUNT]
    assert (record.kind, record.result) == (FindingKind.SHORT, RepairResult.NOT_VERIFIED)
    rig.run(at=NOW + 5 * STEP_S)
    assert rig.repairs().records[ACCOUNT].result is RepairResult.HELD
    assert rig.site.keys == PRESS


# --- a rollback after a dry store ------------------------------------------------------------------


class _RecordBefore(BaseModel, extra="forbid"):
    """An account repair record as the builds before the short repair read it: no ``kind``."""

    at: int
    result: str
    target: str
    writes: list[Any]
    before: dict[str, Any]
    after: dict[str, Any]
    pending_verify: list[str]
    detail: str
    looked_at: int | None = None
    reported: bool = False
    holds_alert: bool = False
    account_speakers: list[str] = []


class _RepairsBeforeWedges(BaseModel, extra="forbid"):
    """``account_repairs`` as 0.2.0 reads it: no ``wedges``, no ``presence``."""

    records: dict[str, _RecordBefore] = {}
    views: dict[str, Any] = {}
    latch: dict[str, Any] | None = None


class _RepairsBeforeShort(_RepairsBeforeWedges, extra="forbid"):
    """``account_repairs`` as the build before the short repair reads it: wedges, no ``presence``."""

    wedges: dict[str, Any] = {}


class _StateKeys(BaseModel, extra="forbid"):
    """The state file's keys every build before the short repair reads, ``extra="forbid"`` included."""

    schema_version: Literal[1]
    last_pass_at: int | None
    service_version: str | None
    version_change: dict[str, Any] | None
    keys: list[Any]
    baselines: dict[str, Any]
    last_seen: dict[str, Any]
    failing_passes: dict[str, Any] = {}
    corrupt_notice: dict[str, Any] | None = None
    first_pass_summary: dict[str, Any] = {}
    notifier_health: dict[str, Any] = {}
    clock_repairs: dict[str, Any] = {}
    message_floors: dict[str, Any] = {}


class _StateFileBefore(_StateKeys, extra="forbid"):
    """The state file as 0.2.0's ``StateDocument`` reads it."""

    account_repairs: _RepairsBeforeWedges = _RepairsBeforeWedges()


class _StateFileBeforeShort(_StateKeys, extra="forbid"):
    """The state file as the build before the short repair reads it."""

    account_repairs: _RepairsBeforeShort = _RepairsBeforeShort()


def test_a_rollback_after_a_dry_store_reads_the_state_with_the_previous_builds_models(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.short_dry = True
    rig.site.speakers[TARGET.ip].presets = presets_body(_without(3))
    confirmed = _confirmed(rig)
    record = rig.repairs().records[ACCOUNT]
    assert (record.kind, record.result) == (FindingKind.SHORT, RepairResult.DRY_RUN)
    # The pass's message carried the report: its delivery marks it, as serve marks it.
    rig.save(mark_account_reported(rig.repairs(), [report.key for report in confirmed.account_reports]))
    # short taken out of kinds: the presence goes at once, the store record once its window is over.
    rig.shorts = False
    window_s = rig.config().account_repair.policy.window_s
    rig.run(at=record.at + window_s - 1)
    held = rig.saved()
    assert "presence" not in held["account_repairs"]
    assert held["account_repairs"]["records"][ACCOUNT]["kind"] == "short"
    for before in (_StateFileBefore, _StateFileBeforeShort):
        with pytest.raises(ValidationError, match="kind"):
            before.model_validate(held)
    rig.run(at=record.at + window_s)
    saved = rig.saved()
    assert ACCOUNT not in saved.get("account_repairs", {}).get("records", {})
    _StateFileBefore.model_validate(saved)
    _StateFileBeforeShort.model_validate(saved)
