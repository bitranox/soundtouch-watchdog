"""The wedge step: which speaker a pass presses, and the two reads, the press and the read after it.

The choice is driven with hand-built pass inputs; the step over HTTP against the in-process site,
whose speaker answers ``/now_playing`` read by read as scripted and wakes only on a press and its
release. The settle's wait writes a marker into the site's request log and moves the fake clocks,
so one list shows the order of every read, save, key and wait, and the elapsed fake time is the
settles' sum. Nothing of ours is patched.
"""

from __future__ import annotations

from dataclasses import replace

import httpx2
import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import ACCOUNT, NOW, PEER, TARGET, account_site
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.application.wedge_repair import WedgePorts, WedgeRepairRun, run_press
from soundtouch_watchdog.domain.account_repair import AccountRepairs, LatchReason, RepairLatch
from soundtouch_watchdog.domain.account_view import RepairInputs
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope
from soundtouch_watchdog.domain.readings import (
    DeviceRef,
    NowPlaying,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
)
from soundtouch_watchdog.domain.repair_types import RefusalReason
from soundtouch_watchdog.domain.watch import AlertKey, KeyState, WatchState
from soundtouch_watchdog.domain.wedge_choice import PressPlan, choose_press
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgePolicy, WedgeRecord, WedgeResult

HOLD_S = 300
ALERTS = AlertPolicy(
    thresholds=dict.fromkeys(FindingKind, 1),
    cooldown_s=3600,
    confirm_hold_s=HOLD_S,
    unreachable_scope=UnreachableScope.SPEAKER,
)
LIVE = WedgePolicy(enabled=True, dry_run=False, window_s=21_600, back_off_s=70, settle_s=5)
MASTER = "F0F000000009"


def _wedged(device: DeviceRef) -> Finding:
    return Finding(FindingKind.WEDGED, device.device_id, device.name, "answers, but /now_playing reports SETUP")


def _reading(device: DeviceRef, *, reachable: bool = True) -> SpeakerReading:
    if not reachable:
        return SpeakerReading(device, reachable=False)
    info = SpeakerInfo(device.device_id, device.name, ACCOUNT, "http://192.0.2.10:8000")
    playing = NowPlaying("SETUP", device.device_id)
    return SpeakerReading(device, reachable=True, info=info, radio_ready=True, wedged=True, playing=playing)


def _confirmed(finding: Finding) -> KeyState:
    # Found HOLD_S ago and armed then: the fold confirms it on this pass.
    return replace(KeyState.first(finding, now=NOW - HOLD_S), confirm_at=NOW)


def _inputs(
    *devices: DeviceRef, confirmed: bool = True, reachable: bool = True, repairs: AccountRepairs | None = None
) -> RepairInputs:
    findings = tuple(_wedged(device) for device in devices)
    keys = {AlertKey.of(f): _confirmed(f) for f in findings} if confirmed else {}
    site = SiteReading(
        ServiceReading(ServiceStatus.UP), speakers=tuple(_reading(d, reachable=reachable) for d in devices)
    )
    return RepairInputs(
        findings=findings,
        site=site,
        watch=WatchState(keys=keys, baselines={}, last_seen={}),
        repairs=AccountRepairs.empty() if repairs is None else repairs,
        now=NOW,
    )


# --- the choice --------------------------------------------------------------------------------------


def test_a_confirmed_wedge_on_a_speaker_read_this_pass_is_planned() -> None:
    choice = choose_press(_inputs(TARGET), policy=LIVE, alerts=ALERTS)
    assert choice.plan == PressPlan(device=TARGET, account=ACCOUNT)
    assert choice.refused == ()


def test_a_speaker_naming_no_account_is_planned_with_none() -> None:
    inputs = _inputs(TARGET)
    (reading,) = inputs.site.speakers
    assert reading.info is not None
    unnamed = replace(reading, info=replace(reading.info, account=""))
    inputs = replace(inputs, site=replace(inputs.site, speakers=(unnamed,)))
    choice = choose_press(inputs, policy=LIVE, alerts=ALERTS)
    assert choice.plan == PressPlan(device=TARGET, account=None)


@pytest.mark.parametrize(
    ("inputs", "policy", "reason"),
    [
        pytest.param(_inputs(TARGET), replace(LIVE, enabled=False), RefusalReason.DISABLED, id="disabled"),
        pytest.param(
            _inputs(
                TARGET,
                repairs=AccountRepairs(
                    records={}, views={}, latch=RepairLatch(since=NOW, reason=LatchReason.SPREAD, detail="spread")
                ),
            ),
            LIVE,
            RefusalReason.LATCHED,
            id="latched",
        ),
        pytest.param(_inputs(TARGET, confirmed=False), LIVE, RefusalReason.NOT_CONFIRMED, id="not-confirmed"),
        pytest.param(_inputs(TARGET, reachable=False), LIVE, RefusalReason.NOT_ANSWERING, id="not-answering"),
    ],
)
def test_a_wedge_that_may_not_be_pressed_is_refused(
    inputs: RepairInputs, policy: WedgePolicy, reason: RefusalReason
) -> None:
    choice = choose_press(inputs, policy=policy, alerts=ALERTS)
    assert choice.plan is None
    assert [(r.reason, r.subject) for r in choice.refused] == [(reason, TARGET.device_id)]


def test_a_stuck_speaker_is_planned_without_its_alert_confirmed_and_no_other_is() -> None:
    inputs = replace(_inputs(TARGET, PEER, confirmed=False), stuck=frozenset({PEER.device_id}))
    choice = choose_press(inputs, policy=LIVE, alerts=ALERTS)
    assert choice.plan is not None
    assert choice.plan.device == PEER
    assert [(r.reason, r.subject) for r in choice.refused] == [(RefusalReason.NOT_CONFIRMED, TARGET.device_id)]


def test_where_serve_looks_a_confirmed_alert_alone_presses_nobody() -> None:
    choice = choose_press(replace(_inputs(TARGET), stuck=frozenset()), policy=LIVE, alerts=ALERTS)
    assert choice.plan is None
    assert [r.reason for r in choice.refused] == [RefusalReason.NOT_CONFIRMED]
    assert "the looks have not seen it stuck" in choice.refused[0].detail


@pytest.mark.parametrize(
    ("after", "planned"),
    [(AfterPress.UNREAD, False), (AfterPress.STILL_WEDGED, False), (AfterPress.STANDBY, True)],
    ids=lambda value: value.value if isinstance(value, AfterPress) else "",
)
def test_no_other_speaker_is_pressed_until_an_undecided_press_was_judged(after: AfterPress, *, planned: bool) -> None:
    pressed = WedgeRecord(at=NOW - 60, name="Peer", account=None, result=WedgeResult.PRESSED, after=after)
    repairs = AccountRepairs.empty().wedge_recorded(PEER.device_id, pressed)
    inputs = replace(_inputs(TARGET, repairs=repairs), stuck=frozenset({TARGET.device_id}))
    choice = choose_press(inputs, policy=LIVE, alerts=ALERTS)
    assert (choice.plan is not None) is planned
    assert [r.reason for r in choice.refused] == ([] if planned else [RefusalReason.IN_WINDOW])


def test_the_alert_cooldown_holds_a_stuck_speaker_back_too() -> None:
    inputs = replace(_inputs(TARGET), stuck=frozenset({TARGET.device_id}))
    alerted = {
        key: replace(state, streak=0, confirm_at=None, last_alert_at=NOW - 599)
        for key, state in inputs.watch.keys.items()
    }
    choice = choose_press(replace(inputs, watch=replace(inputs.watch, keys=alerted)), policy=LIVE, alerts=ALERTS)
    assert choice.plan is None
    assert [r.reason for r in choice.refused] == [RefusalReason.IN_COOLDOWN]


def test_one_speaker_is_pressed_per_pass_in_subject_order() -> None:
    choice = choose_press(_inputs(PEER, TARGET), policy=LIVE, alerts=ALERTS)
    assert choice.plan is not None
    assert choice.plan.device == TARGET
    assert [(r.reason, r.subject) for r in choice.refused] == [(RefusalReason.ONE_PER_PASS, PEER.device_id)]


def test_only_wedged_findings_are_pressed() -> None:
    inputs = _inputs(TARGET)
    short = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3")
    choice = choose_press(replace(inputs, findings=(short,)), policy=LIVE, alerts=ALERTS)
    assert choice == choose_press(replace(inputs, findings=()), policy=LIVE, alerts=ALERTS)
    assert choice.plan is None


# --- the step ----------------------------------------------------------------------------------------


def _now_playing(device_id: str, source: str) -> tuple[int, bytes]:
    return 200, f'<nowPlaying deviceID="{device_id}" source="{source}"/>'.encode()


SETUP = _now_playing(TARGET.device_id, "SETUP")
WRONG_STATE = (500, b"<errors><error>EVENT_IN_WRONG_STATE</error></errors>")
STANDBY = _now_playing(TARGET.device_id, "STANDBY")
NP = "GET http://192.0.2.11:8090/now_playing"
KEY = "POST http://192.0.2.11:8090/key"


class _Step:
    """The site with a wedged target, the step's ports, and one log of everything it did."""

    def __init__(self, *, reads: list[tuple[int, bytes]], after: tuple[int, bytes] = STANDBY) -> None:
        self.site: FakeSite = account_site()
        speaker = self.site.speakers[TARGET.ip]
        speaker.now_playing_status, speaker.now_playing = SETUP
        speaker.now_playing_next = list(reads)
        speaker.after_press = after
        self.monotonic = ManualMonotonic()
        self.clock = FakeClock(NOW)

    def wait(self, seconds: float) -> None:
        self.site.requests.append(f"WAIT {seconds:g}")
        self.monotonic.advance(seconds)
        self.clock.advance(seconds)

    def save(self, repairs: AccountRepairs) -> None:
        self.site.requests.append(f"SAVE {repairs.wedges[TARGET.device_id].result.value}")

    def run(
        self, *, policy: WedgePolicy = LIVE, live: bool = True, budget_s: float = 150.0
    ) -> tuple[WedgeRepairRun, AccountRepairs]:
        transport = self.site.transport()
        presser = HttpKeyPresser(timeout_s=8.0, budget_s=30.0, transport=transport) if live else None
        run = WedgeRepairRun(
            policy=policy,
            budget_s=budget_s,
            read_budget_s=30.0,
            reader=HttpSpeakerReader(httpx2.Client(transport=transport), budget_s=30.0),
            clock=self.clock,
            ports=WedgePorts(presser=presser, wait=self.wait, monotonic=self.monotonic),
            save=self.save,
        )
        return run, AccountRepairs.empty()

    def events(self) -> list[str]:
        return [r for r in self.site.requests if r in (NP, KEY) or r.startswith(("WAIT", "SAVE"))]


PLAN = PressPlan(device=TARGET, account=ACCOUNT)


def test_two_wedged_reads_then_one_press_then_a_read_after_it() -> None:
    step = _Step(reads=[SETUP, WRONG_STATE])
    run, repairs = step.run()
    result = run_press(PLAN, repairs, run=run)
    assert step.events() == [NP, "WAIT 5", NP, "SAVE in-progress", KEY, KEY, "WAIT 5", NP]
    assert step.site.keys == [(TARGET.ip, "press", "POWER"), (TARGET.ip, "release", "POWER")]
    assert step.monotonic() == 10.0
    record = result.repairs.wedges[TARGET.device_id]
    assert (record.result, record.after, record.at) == (WedgeResult.PRESSED, AfterPress.STANDBY, NOW)
    assert result.record == record
    assert result.repairs.latch is None


@pytest.mark.parametrize(
    ("reads", "events"),
    [
        pytest.param([STANDBY], [NP], id="first-read-clear"),
        pytest.param([SETUP, STANDBY], [NP, "WAIT 5", NP], id="flips-before-the-second"),
        pytest.param([SETUP, (404, b"")], [NP, "WAIT 5", NP], id="second-read-unanswered"),
    ],
)
def test_a_read_that_is_not_wedged_presses_nothing(reads: list[tuple[int, bytes]], events: list[str]) -> None:
    step = _Step(reads=reads)
    run, repairs = step.run()
    result = run_press(PLAN, repairs, run=run)
    assert step.events() == events
    assert step.site.keys == []
    record = result.repairs.wedges[TARGET.device_id]
    assert (record.result, record.by_dry_run) == (WedgeResult.CLEARED, False)


@pytest.mark.parametrize("unused", ["presets", "sources", "clock_time"])
def test_an_endpoint_the_step_does_not_use_cannot_clear_a_wedged_read(unused: str) -> None:
    # The step decides on /info and /now_playing alone; a failure of any other endpoint (a 404
    # here) is no answer about the wedge, so the speaker read wedged twice is pressed.
    step = _Step(reads=[SETUP, SETUP])
    setattr(step.site.speakers[TARGET.ip], unused, None)
    run, repairs = step.run()
    result = run_press(PLAN, repairs, run=run)
    assert step.events() == [NP, "WAIT 5", NP, "SAVE in-progress", KEY, KEY, "WAIT 5", NP]
    assert result.repairs.wedges[TARGET.device_id].result is WedgeResult.PRESSED
    paths = {r.rsplit("/", 1)[-1] for r in step.site.requests if r.startswith("GET http://192.0.2.11:8090/")}
    assert paths == {"info", "now_playing"}


DRY_STEPS = pytest.mark.parametrize(
    ("policy", "live"), [(replace(LIVE, dry_run=True), True), (LIVE, False)], ids=["dry-run", "no-presser"]
)


@DRY_STEPS
def test_a_dry_run_reads_twice_and_sends_no_key(policy: WedgePolicy, live: bool) -> None:
    step = _Step(reads=[SETUP, SETUP])
    run, repairs = step.run(policy=policy, live=live)
    result = run_press(PLAN, repairs, run=run)
    assert step.events() == [NP, "WAIT 5", NP]
    assert step.site.keys == []
    record = result.repairs.wedges[TARGET.device_id]
    assert (record.result, record.by_dry_run) == (WedgeResult.DRY_RUN, True)


@DRY_STEPS
def test_a_dry_run_s_cleared_step_is_recorded_as_a_dry_run_s(policy: WedgePolicy, live: bool) -> None:
    # So it never holds back the first live press once the repair goes live.
    step = _Step(reads=[SETUP, STANDBY])
    run, repairs = step.run(policy=policy, live=live)
    result = run_press(PLAN, repairs, run=run)
    record = result.repairs.wedges[TARGET.device_id]
    assert (record.result, record.by_dry_run) == (WedgeResult.CLEARED, True)


def test_a_press_that_never_landed_is_not_read_after() -> None:
    step = _Step(reads=[SETUP, SETUP])
    step.site.key_answers(TARGET.ip, press=400)
    run, repairs = step.run()
    result = run_press(PLAN, repairs, run=run)
    assert step.events() == [NP, "WAIT 5", NP, "SAVE in-progress", KEY]
    record = result.repairs.wedges[TARGET.device_id]
    assert (record.result, record.after) == (WedgeResult.PRESS_FAILED, None)


def test_a_press_whose_answer_was_lost_is_read_after_as_any_press() -> None:
    step = _Step(reads=[SETUP, SETUP])
    step.site.key_answers(TARGET.ip, press=500)
    run, repairs = step.run()
    result = run_press(PLAN, repairs, run=run)
    assert step.events() == [NP, "WAIT 5", NP, "SAVE in-progress", KEY, KEY, "WAIT 5", NP]
    assert result.repairs.wedges[TARGET.device_id].result is WedgeResult.PRESSED


@pytest.mark.parametrize("release", [500, None], ids=["release-refused", "release-not-sent"])
def test_a_press_whose_release_was_lost_is_judged_by_what_the_speaker_does(release: int | None) -> None:
    # A speaker acts on the press alone, so one woken into playback counts as woken.
    step = _Step(reads=[SETUP, SETUP], after=_now_playing(TARGET.device_id, "AUX"))
    step.site.key_answers(TARGET.ip, release=release)
    run, repairs = step.run()
    result = run_press(PLAN, repairs, run=run)
    record = result.repairs.wedges[TARGET.device_id]
    assert (record.result, record.after) == (WedgeResult.WOKE, AfterPress.PLAYING)


@pytest.mark.parametrize(
    ("after", "result", "seen", "device"),
    [
        pytest.param(STANDBY, WedgeResult.PRESSED, AfterPress.STANDBY, "", id="standby"),
        pytest.param(SETUP, WedgeResult.PRESSED, AfterPress.STILL_WEDGED, "", id="still-wedged"),
        pytest.param((404, b""), WedgeResult.PRESSED, AfterPress.UNREAD, "", id="unread"),
        pytest.param(
            _now_playing(TARGET.device_id, "LOCAL_INTERNET_RADIO"), WedgeResult.WOKE, AfterPress.PLAYING, "", id="own"
        ),
        pytest.param(
            _now_playing(MASTER, "LOCAL_INTERNET_RADIO"), WedgeResult.WOKE, AfterPress.ZONE, MASTER, id="zone"
        ),
    ],
)
def test_the_read_after_the_press_decides_the_record(
    after: tuple[int, bytes], result: WedgeResult, seen: AfterPress, device: str
) -> None:
    step = _Step(reads=[SETUP, SETUP], after=after)
    run, repairs = step.run()
    record = run_press(PLAN, repairs, run=run).repairs.wedges[TARGET.device_id]
    assert (record.result, record.after, record.playing_device) == (result, seen, device)


def test_a_speaker_that_woke_into_the_zone_latches_and_is_named() -> None:
    step = _Step(reads=[SETUP, SETUP], after=_now_playing(MASTER, "LOCAL_INTERNET_RADIO"))
    run, repairs = step.run()
    repairs = run_press(PLAN, repairs, run=run).repairs
    assert repairs.latch is not None
    assert repairs.latch.reason is LatchReason.WOKE_AFTER_PRESS
    assert MASTER in repairs.latch.detail


def test_a_step_the_budget_cannot_carry_reads_nothing() -> None:
    step = _Step(reads=[SETUP, SETUP])
    run, repairs = step.run(budget_s=129.0)
    result = run_press(PLAN, repairs, run=run)
    assert result.refused is not None
    assert result.refused.reason is RefusalReason.NO_TIME
    assert (result.record, result.repairs, step.site.requests) == (None, repairs, [])


def test_the_budget_carries_three_reads_the_press_and_both_settles() -> None:
    step = _Step(reads=[STANDBY])
    run, repairs = step.run(budget_s=130.0)
    assert run_press(PLAN, repairs, run=run).refused is None


def test_another_box_at_the_speaker_s_address_is_never_pressed() -> None:
    # DHCP can pass the address on: a wedged box answering there is not the speaker the alert names.
    step = _Step(reads=[])
    step.site.another_box_at(TARGET.ip, device_id="F0F0000000AA", name="Speaker 9", account=ACCOUNT)
    run, repairs = step.run()
    result = run_press(PLAN, repairs, run=run)
    assert step.site.keys == []
    assert result.repairs.wedges[TARGET.device_id].result is WedgeResult.CLEARED
