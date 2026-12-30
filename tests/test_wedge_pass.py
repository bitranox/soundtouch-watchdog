"""The wedge step inside a watched pass: the real adapters, the in-process site and the real state file.

Every pass runs through ``run_pass`` with the ``FakeSite`` (whose wedged speaker wakes to standby
only on a press and its release), a fixed clock per pass, the file state store in ``tmp_path`` and
the production key presser. ``wedged`` alerts at its default threshold of 2 with a 300 s confirm
hold, so the third pass, ten minutes apart, is the first that may press.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

import pydantic_core
import pytest
from message_levels import every_message
from pydantic import BaseModel, ValidationError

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
    TARGET,
    account_site,
    orion_rows,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, PassPorts, run_pass
from soundtouch_watchdog.application.wedge_repair import WedgePorts
from soundtouch_watchdog.domain.account_repair import AccountRepairs, LatchReason, latch_words
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.watch import AlertKey
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgePolicy, WedgeRecord, WedgeResult
from soundtouch_watchdog.domain.wedge_report import mark_wedge_reported

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.application.ports import StateStore

NOW = 1_790_519_400
STEP_S = 600
WEDGE = WedgePolicy(enabled=True, dry_run=False, window_s=21_600, back_off_s=70, settle_s=5)
KEY = AlertKey(FindingKind.WEDGED, TARGET.device_id)
SETUP = f'<nowPlaying deviceID="{TARGET.device_id}" source="SETUP"/>'.encode()
STANDBY = f'<nowPlaying deviceID="{TARGET.device_id}" source="STANDBY"/>'.encode()
PRESS = [(TARGET.ip, "press", "POWER"), (TARGET.ip, "release", "POWER")]
READ_NOW_PLAYING = f"GET http://{TARGET.ip}:8090/now_playing"
STEP_LOGGER = "soundtouch_watchdog.application.watch_pass"


@dataclass
class Rig:
    """The account site with its target wedged, the settings, and every settle the step waited."""

    site: FakeSite
    settings: WatchdogSettings
    policy: WedgePolicy = WEDGE
    waited: list[float] = field(default_factory=list[float])

    def store(self) -> StateStore:
        return state_store_opener(clock=FixedClock(NOW))(self.settings, create=True)

    def run(self, *, at: int, kind: PassKind = PassKind.SITE, stuck: bool = False) -> PassOutcome:
        opener = site_opener(transport=self.site.transport(), clock=FixedClock(at))
        presser = HttpKeyPresser(timeout_s=8.0, budget_s=30.0, transport=self.site.transport())
        ports = WedgePorts(presser=presser, wait=self.waited.append, monotonic=ManualMonotonic())
        # The rig injects the wedge policy, so its kinds list wedged as a site with it live does.
        words = latch_words({*self.settings.repair.kinds, FindingKind.WEDGED})
        config = replace(pass_config(self.settings, notifiers=("email",)), wedge_repair=self.policy, latch_words=words)
        with opener(self.settings) as access:
            found = frozenset({TARGET.device_id}) if stuck else frozenset[str]()
            chosen = PassPorts(wedge_repair=ports, stuck=found)
            return run_pass(access, self.store(), kind=kind, config=config, ports=chosen)

    def repairs(self) -> AccountRepairs:
        store = self.store()
        with store.lock():
            return store.load().account_repairs

    def save(self, repairs: AccountRepairs) -> None:
        store = self.store()
        with store.lock():
            store.save(replace(store.load(), account_repairs=repairs))


def _rig(tmp_path: Path, *, repair: RepairSettings | None = None, whole: bool = True) -> Rig:
    site = account_site()
    if whole:
        site.stored.update(dict.fromkeys(site.stored, stored_body(orion_rows())))
    speaker = site.speakers[TARGET.ip]
    speaker.now_playing = SETUP
    speaker.after_press = (200, STANDBY)
    settings = WatchdogSettings(
        service_url=SERVICE,
        intervals=Intervals(site_pass_s=STEP_S, pass_deadline_s=441),
        alerts=AlertSettings(site="home", confirm_hold_s=300),
        messages=every_message(),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings() if repair is None else repair,
    )
    return Rig(site=site, settings=settings)


def _wedge(rig: Rig) -> WedgeRecord:
    wedges = rig.repairs().wedges
    assert TARGET.device_id in wedges, "the state keeps no wedge record of the target"
    return wedges[TARGET.device_id]


def test_a_confirmed_wedge_is_pressed_once_and_judged_by_a_later_pass(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.run(at=NOW)
    rig.run(at=NOW + STEP_S)
    assert rig.site.keys == []
    pressed = rig.run(at=NOW + 2 * STEP_S)
    assert rig.site.keys == PRESS
    assert rig.waited == [WEDGE.settle_s, WEDGE.settle_s]
    assert (_wedge(rig).result, _wedge(rig).after) == (WedgeResult.PRESSED, AfterPress.STANDBY)
    # The alert waits for the press's verdict.
    assert KEY not in pressed.folded.alerts
    judged = rig.run(at=NOW + 3 * STEP_S)
    assert _wedge(rig).result is WedgeResult.HELD
    assert KEY not in judged.folded.alerts
    assert rig.site.keys == PRESS
    # The verdict owes a report; the pass's mail carries it.
    assert [r.record.result for r in judged.wedge_reports] == [WedgeResult.HELD]
    message = judged.routed["email"].message
    assert message is not None
    assert f"{TARGET.name} ({TARGET.device_id}): POWER press at " in message.body
    assert judged.routed["email"].wedge_repairs == (judged.wedge_reports[0].key,)


def test_a_speaker_the_looks_found_stuck_is_pressed_before_its_alert_is_confirmed(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    assert rig.run(at=NOW).wedge_tried == {}
    outcome = rig.run(at=NOW + 180, kind=PassKind.RECHECK, stuck=True)
    assert rig.site.keys == PRESS
    assert outcome.wedge_tried == {TARGET.device_id: _wedge(rig)}
    assert _wedge(rig).after is AfterPress.STANDBY
    # A later regular pass judges it, and the owner hears of the repair but never of an alert.
    judged = rig.run(at=NOW + STEP_S)
    assert _wedge(rig).result is WedgeResult.HELD
    assert KEY not in judged.folded.alerts


def test_a_stuck_speaker_that_a_read_before_the_key_finds_free_is_not_pressed(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.run(at=NOW)
    # The pass itself still reads it wedged; the step's own first read no longer does.
    speaker = rig.site.speakers[TARGET.ip]
    speaker.now_playing_next = [(200, SETUP)]
    speaker.now_playing = STANDBY
    rig.run(at=NOW + 180, kind=PassKind.RECHECK, stuck=True)
    assert _wedge(rig).result is WedgeResult.CLEARED
    assert rig.site.keys == []


def test_a_stuck_speaker_inside_its_window_is_not_pressed_again(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.run(at=NOW)
    rig.run(at=NOW + 180, kind=PassKind.RECHECK, stuck=True)
    rig.site.speakers[TARGET.ip].now_playing = SETUP
    rig.run(at=NOW + 480, kind=PassKind.RECHECK, stuck=True)
    assert rig.site.keys == PRESS


def test_a_press_still_awaiting_its_verdict_is_not_reported(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    outcomes = [rig.run(at=NOW + n * STEP_S) for n in range(3)]
    assert _wedge(rig).result is WedgeResult.PRESSED
    assert outcomes[-1].wedge_reports == ()


def test_a_speaker_that_woke_is_reported_urgently_and_latches(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    # It joined the zone its peer plays: the report names the peer by the name the pass read.
    rig.site.speakers[TARGET.ip].after_press = (
        200,
        f'<nowPlaying deviceID="{PEER.device_id}" source="LOCAL_INTERNET_RADIO"/>'.encode(),
    )
    outcomes = [rig.run(at=NOW + n * STEP_S) for n in range(3)]
    assert _wedge(rig).result is WedgeResult.WOKE
    message = outcomes[-1].routed["email"].message
    assert message is not None
    assert message.urgent
    assert f"the house zone plays the stream of {PEER.name} ({PEER.device_id}); " in message.body
    assert "preset and POWER-press repair is off until repair-reset; check what the speaker plays" in message.body
    latch = rig.repairs().latch
    assert latch is not None
    assert latch.reason is LatchReason.WOKE_AFTER_PRESS


def _pressed_unread_then(rig: Rig, now_playing: bytes) -> PassOutcome:
    """Press with the read right after it failing, then judge on a pass that reads ``now_playing``."""
    speaker = rig.site.speakers[TARGET.ip]
    speaker.after_press = (500, b"")
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    assert (_wedge(rig).result, _wedge(rig).after) == (WedgeResult.PRESSED, AfterPress.UNREAD)
    speaker.now_playing_status, speaker.now_playing = 200, now_playing
    return rig.run(at=NOW + 3 * STEP_S)


def test_a_press_judged_playing_in_the_zone_woke_latches_and_names_the_zone_s_speaker(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    zone = f'<nowPlaying deviceID="{PEER.device_id}" source="LOCAL_INTERNET_RADIO"/>'.encode()
    judged = _pressed_unread_then(rig, zone)
    assert (_wedge(rig).result, _wedge(rig).after) == (WedgeResult.WOKE, AfterPress.ZONE)
    message = judged.routed["email"].message
    assert message is not None
    assert message.urgent
    assert f"the house zone plays the stream of {PEER.name} ({PEER.device_id}); " in message.body
    latch = rig.repairs().latch
    assert latch is not None
    assert latch.reason is LatchReason.WOKE_AFTER_PRESS
    assert latch.detail.endswith(f"({PEER.device_id})")


def test_a_press_judged_playing_its_own_station_woke_and_latches(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    own = f'<nowPlaying deviceID="{TARGET.device_id}" source="LOCAL_INTERNET_RADIO"/>'.encode()
    judged = _pressed_unread_then(rig, own)
    assert (_wedge(rig).result, _wedge(rig).after) == (WedgeResult.WOKE, AfterPress.PLAYING)
    message = judged.routed["email"].message
    assert message is not None
    assert message.urgent
    latch = rig.repairs().latch
    assert latch is not None
    assert latch.reason is LatchReason.WOKE_AFTER_PRESS


def test_a_press_judged_woke_latches_before_the_same_pass_presses_another_wedged_speaker(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    # A power cut wedged both: the pass that judges the first press is also the second speaker's turn.
    peer = rig.site.speakers[PEER.ip]
    peer.now_playing = f'<nowPlaying deviceID="{PEER.device_id}" source="SETUP"/>'.encode()
    peer.after_press = (200, f'<nowPlaying deviceID="{PEER.device_id}" source="STANDBY"/>'.encode())
    own = f'<nowPlaying deviceID="{TARGET.device_id}" source="LOCAL_INTERNET_RADIO"/>'.encode()
    judged = _pressed_unread_then(rig, own)
    peer_key = judged.folded.keys.get(AlertKey(FindingKind.WEDGED, PEER.device_id))
    assert peer_key is not None, "the peer does not read wedged"
    assert peer_key.confirm_at is not None, "the peer's wedge has no confirm time"
    assert peer_key.confirm_at <= judged.now, "the peer's wedge is not confirmed: no press was ever due"
    assert _wedge(rig).result is WedgeResult.WOKE
    latch = rig.repairs().latch
    assert latch is not None
    assert latch.reason is LatchReason.WOKE_AFTER_PRESS
    assert rig.site.keys == PRESS, "the pass that latched still pressed POWER on another speaker"
    message = judged.routed["email"].message
    assert message is not None
    assert message.urgent


def test_a_press_still_wedged_at_the_settle_then_read_playing_woke_and_latches(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    # A box that wakes later than the settle: the read after the press still finds it wedged.
    rig.site.speakers[TARGET.ip].after_press = (200, SETUP)
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    assert (_wedge(rig).result, _wedge(rig).after) == (WedgeResult.PRESSED, AfterPress.STILL_WEDGED)
    own = f'<nowPlaying deviceID="{TARGET.device_id}" source="LOCAL_INTERNET_RADIO"/>'.encode()
    rig.site.speakers[TARGET.ip].now_playing = own
    judged = rig.run(at=NOW + 3 * STEP_S)
    assert (_wedge(rig).result, _wedge(rig).after) == (WedgeResult.WOKE, AfterPress.PLAYING)
    latch = rig.repairs().latch
    assert latch is not None
    assert latch.reason is LatchReason.WOKE_AFTER_PRESS
    message = judged.routed["email"].message
    assert message is not None
    assert message.urgent


def test_a_press_read_in_standby_then_played_by_a_person_is_held_and_latches_nothing(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    assert (_wedge(rig).result, _wedge(rig).after) == (WedgeResult.PRESSED, AfterPress.STANDBY)
    # The press worked; someone then starts the speaker's own station before the judging pass.
    own = f'<nowPlaying deviceID="{TARGET.device_id}" source="LOCAL_INTERNET_RADIO"/>'.encode()
    rig.site.speakers[TARGET.ip].now_playing = own
    judged = rig.run(at=NOW + 3 * STEP_S)
    assert (_wedge(rig).result, _wedge(rig).after) == (WedgeResult.HELD, AfterPress.STANDBY)
    assert rig.repairs().latch is None
    message = judged.routed["email"].message
    assert message is not None
    assert not message.urgent


def test_a_press_judged_in_standby_held_and_latches_nothing(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    judged = _pressed_unread_then(rig, STANDBY)
    assert _wedge(rig).result is WedgeResult.HELD
    assert rig.repairs().latch is None
    message = judged.routed["email"].message
    assert message is not None
    assert not message.urgent


def test_a_recheck_does_not_judge_a_press(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    rig.run(at=NOW + 2 * STEP_S + 300, kind=PassKind.RECHECK)
    assert _wedge(rig).result is WedgeResult.PRESSED


def test_a_press_left_in_progress_latches_at_the_next_load_and_nothing_is_pressed(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    left = WedgeRecord(at=NOW - 60, name=TARGET.name, account=ACCOUNT, result=WedgeResult.IN_PROGRESS)
    rig.save(AccountRepairs.empty().wedge_recorded(TARGET.device_id, left))
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    repairs = rig.repairs()
    assert _wedge(rig).result is WedgeResult.INTERRUPTED
    assert repairs.latch is not None
    assert repairs.latch.reason is LatchReason.INTERRUPTED
    assert rig.site.keys == []


def test_a_dry_run_reads_twice_and_presses_nothing(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.policy = replace(WEDGE, dry_run=True)
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    assert rig.site.keys == []
    assert _wedge(rig).result is WedgeResult.DRY_RUN
    assert rig.waited == [WEDGE.settle_s]


def test_a_pass_that_read_for_a_press_repairs_no_account(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # The peer's copy lacks button 3 while it holds it: account-short, confirmed with the wedge.
    repair = RepairSettings(enabled=True, speaker_service_url=SERVICE, repair_budget_s=245)
    rig = _rig(tmp_path, repair=repair, whole=False)
    caplog.set_level(logging.INFO, logger=STEP_LOGGER)
    for n in range(3):
        rig.run(at=NOW + n * STEP_S)
    assert rig.site.keys == PRESS
    assert rig.site.adopted == []
    assert rig.repairs().records == {}
    refused = [r.getMessage() for r in caplog.records if "account repair refused (one-per-pass)" in r.getMessage()]
    assert refused == [
        f"account repair refused (one-per-pass) for {PEER.device_id}: "
        f"one repair per pass: {TARGET.name} was pressed POWER on this one"
    ]


def test_a_step_that_sent_no_key_leaves_the_account_repair_free_and_backs_off_one_judging_age(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repair = RepairSettings(enabled=True, speaker_service_url=SERVICE, repair_budget_s=245)
    rig = _rig(tmp_path, repair=repair, whole=False)
    caplog.set_level(logging.INFO, logger=STEP_LOGGER)
    rig.run(at=NOW)
    rig.run(at=NOW + STEP_S)
    # The pass's own read and the step's first read find it wedged; the step's second read does not.
    rig.site.speakers[TARGET.ip].now_playing_next = [(200, SETUP), (200, SETUP), (200, STANDBY)]
    caplog.clear()
    cleared = rig.run(at=NOW + 2 * STEP_S)
    assert rig.site.keys == []
    assert _wedge(rig).result is WedgeResult.CLEARED
    # No key reached a speaker, so the account step plans by its own rules: here the wedged
    # speaker keeps the account from reading whole, never the one-repair-per-pass rule.
    account_step = [r.getMessage() for r in caplog.records if r.getMessage().startswith("account repair refused")]
    assert [line.split(" for ")[0] for line in account_step] == ["account repair refused (not-quiet)"]
    message = cleared.routed["email"].message
    assert message is not None
    assert "Repair: not pressed: at " in message.body
    assert "did not read wedged, so no key was sent; it may be read for a press again after " in message.body
    # Still wedged a moment later: inside the step's back-off, only the pass's own read reads it.
    before = len(rig.site.requests)
    rig.run(at=NOW + 2 * STEP_S + WEDGE.back_off_s - 1)
    assert rig.site.requests[before:].count(READ_NOW_PLAYING) == 1
    assert rig.site.keys == []
    # One judging age after the step, the speaker is read for a press again and pressed.
    rig.run(at=NOW + 2 * STEP_S + WEDGE.back_off_s)
    assert rig.site.keys == PRESS
    assert _wedge(rig).result is WedgeResult.PRESSED


def test_a_dry_run_s_cleared_step_does_not_hold_back_the_first_live_press(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.policy = replace(WEDGE, dry_run=True)
    rig.run(at=NOW)
    rig.run(at=NOW + STEP_S)
    rig.site.speakers[TARGET.ip].now_playing_next = [(200, SETUP), (200, SETUP), (200, STANDBY)]
    rig.run(at=NOW + 2 * STEP_S)
    assert _wedge(rig).result is WedgeResult.CLEARED
    # The repair goes live inside that step's back-off: the first live pass presses all the same.
    rig.policy = WEDGE
    rig.run(at=NOW + 2 * STEP_S + 1)
    assert rig.site.keys == PRESS
    assert _wedge(rig).result is WedgeResult.PRESSED


class _AccountRepairsBefore(BaseModel, extra="forbid"):
    """``account_repairs`` as 0.2.0's model reads it: no ``wedges`` key."""

    records: dict[str, Any] = {}
    views: dict[str, Any] = {}
    latch: dict[str, Any] | None = None


class _StateFileBefore(BaseModel, extra="forbid"):
    """The state file's keys as 0.2.0's ``StateDocument`` reads them, ``extra="forbid"`` included.

    The values are left to 0.2.0's own models; what a rollback trips on is a key it does not know.
    """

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
    account_repairs: _AccountRepairsBefore = _AccountRepairsBefore()


def _saved(rig: Rig) -> dict[str, Any]:
    saved: dict[str, Any] = pydantic_core.from_json(rig.store().path.read_bytes())
    return saved


def test_a_rollback_after_a_dry_run_reads_the_state_with_the_previous_build_s_model(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.policy = replace(WEDGE, dry_run=True)
    outcomes = [rig.run(at=NOW + n * STEP_S) for n in range(3)]
    assert _wedge(rig).result is WedgeResult.DRY_RUN
    # The pass's message carried the report: its delivery marks it, as serve marks it.
    rig.save(mark_wedge_reported(rig.repairs(), [report.key for report in outcomes[-1].wedge_reports]))
    # wedged taken out of kinds, and the press's window over: the next pass drops the record.
    rig.policy = replace(WEDGE, enabled=False)
    rig.run(at=NOW + 2 * STEP_S + WEDGE.window_s)
    saved = _saved(rig)
    assert "wedges" not in saved.get("account_repairs", {})
    _StateFileBefore.model_validate(saved)


def test_a_held_speaker_keeps_its_record_and_blocks_the_rollback(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    stuck = WedgeRecord(
        at=NOW,
        name=TARGET.name,
        account=ACCOUNT,
        result=WedgeResult.DID_NOT_HOLD,
        after=AfterPress.STILL_WEDGED,
        reported=True,
    )
    rig.save(AccountRepairs.empty().wedge_recorded(TARGET.device_id, stuck))
    rig.policy = replace(WEDGE, enabled=False)
    rig.run(at=NOW + 2 * WEDGE.window_s)
    saved = _saved(rig)
    assert TARGET.device_id in saved.get("account_repairs", {}).get("wedges", {})
    with pytest.raises(ValidationError, match="wedges"):
        _StateFileBefore.model_validate(saved)


def test_a_held_speaker_s_wedged_alert_says_it_will_not_be_pressed_and_names_the_manual_step(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    stuck = WedgeRecord(
        at=NOW - 10 * WEDGE.window_s,
        name=TARGET.name,
        account=ACCOUNT,
        result=WedgeResult.NOT_VERIFIED,
        after=AfterPress.UNREAD,
        reported=True,
    )
    rig.save(AccountRepairs.empty().wedge_recorded(TARGET.device_id, stuck))
    outcomes = [rig.run(at=NOW + n * STEP_S) for n in range(3)]
    assert rig.site.keys == []
    alerted = outcomes[-1]
    assert KEY in alerted.folded.alerts
    message = alerted.routed["email"].message
    assert message is not None
    assert "Repair: held: its POWER press at " in message.body
    assert (
        "the watchdog will not press it again (POWER is a toggle); restart the speaker (pull its power plug, then "
        f"plug it back in), then run `soundtouch-watchdog release-speaker {TARGET.device_id}`"
    ) in message.body
