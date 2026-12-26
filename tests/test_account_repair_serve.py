"""The account repair end to end in the serve loop: the production writer, the fake site, the real state file.

The loop runs on a fake clock. The first pass finds the account whole and takes every
last-known-good; from then on the account's copy lacks button 3 while both speakers hold it. The
next site pass arms the confirm hold, the recheck one hold later confirms the fault and repairs it,
and the next site pass judges the repair. Each test changes one thing about that run.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx2
import pytest
from message_levels import every_message

from soundtouch_watchdog.adapters.config.watchdog import (
    AccountRepairSettings,
    AlertSettings,
    Intervals,
    RepairSettings,
    StateSettings,
    WatchdogSettings,
    account_repair_policy,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    PEER,
    SERVICE,
    SIX,
    TARGET,
    account_site,
    add_other_account,
    orion_preset,
    orion_rows,
    presets_body,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SimulatedKill, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import FileStateStore, SettingsFile, state_store_opener
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.composition import ServeMakers, serve_loop_builder, writer_for
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, AccountRepairs, LatchReason
from soundtouch_watchdog.domain.repair_types import RepairResult

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from contextlib import AbstractContextManager
    from pathlib import Path

    from soundtouch_watchdog.application.pass_guard import StateLock
    from soundtouch_watchdog.application.site import SiteAccess
    from soundtouch_watchdog.domain.digest import Message

    #: Wraps the loop's own store's lock (the store a pass loads and saves through).
    type Locking = Callable[[FileStateStore], StateLock]

T0 = 1_790_520_000
SITE_S = 600
HOLD_S = 300
WHOLE = stored_body(orion_rows())
#: The passes of the run: the whole account, the fault armed, the repair on the recheck, the verdict.
REPAIR_AT = T0 + SITE_S + HOLD_S
JUDGED_AT = T0 + 2 * SITE_S


def _settings(tmp_path: Path, *, enabled: bool = True, live: bool = True, master_dry: bool = False) -> WatchdogSettings:
    return WatchdogSettings(
        service_url=SERVICE,
        clock_tolerance_s=30 * 86_400,
        # A live account repair is sized for all six buttons: 245 s, and the 441 s deadline that needs.
        intervals=Intervals(site_pass_s=SITE_S, station_pass_s=86_400, pass_deadline_s=441),
        alerts=AlertSettings(site="home", confirm_hold_s=HOLD_S, min_interval_s=0),
        messages=every_message({"ntfy": {"start": False}}),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(
            enabled=enabled,
            dry_run=master_dry,
            speaker_service_url=SERVICE,
            repair_budget_s=245,
            account=AccountRepairSettings(dry_run=not live),
        ),
    )


def _no_events() -> list[Callable[[int], None]]:
    return []


@dataclass
class Rig:
    """One serve loop's world, and what happens to the site at which moment."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock = field(default_factory=lambda: FakeClock(T0))
    timers: RecordingTimers = field(default_factory=RecordingTimers)
    exits: list[int] = field(default_factory=list[int])
    waited: list[float] = field(default_factory=list[float])
    #: Called with the pass's time before each pass opens the site.
    events: list[Callable[[int], None]] = field(default_factory=_no_events)
    transport: httpx2.MockTransport | None = None

    def store(self) -> FileStateStore:
        return FileStateStore(state_file(self.settings.state), clock=self.clock, create=True)

    def loop(
        self, notifier: SpyNotifier, *, wait: Callable[[float], None] | None = None, lock: Locking | None = None
    ) -> ServeLoop:
        opener = site_opener(transport=self.transport or self.site.transport(), clock=self.clock)

        def open_site() -> AbstractContextManager[SiteAccess]:
            for event in self.events:
                event(self.clock.now())
            return opener(self.settings)

        store = self.store()
        ports = ServePorts(
            open_site=open_site,
            store=store,
            notifiers=(notifier,),
            clock=self.clock,
            repair_writer=writer_for(self.settings, transport=self.site.transport()),
        )
        deadline = ProcessDeadline(timers=self.timers, exit_process=self.exits.append, monotonic=self.clock.monotonic)
        chosen = None if lock is None else lock(store)
        seams = ServeSeams(lock=chosen, deadline=deadline, repair_wait=wait or self.waited.append)
        return ServeLoop(ports, serve_config(self.settings, notifiers=["ntfy"]), seams=seams)

    def run(
        self, *, passes: int, wait: Callable[[float], None] | None = None, lock: Locking | None = None
    ) -> SpyNotifier:
        notifier = SpyNotifier("ntfy")
        self.loop(notifier, wait=wait, lock=lock).run(ClockedStop(self.clock, waits=passes - 1))
        return notifier

    def repairs(self) -> AccountRepairs:
        store = self.store()
        with store.lock():
            return store.load().account_repairs

    def record(self, account: str = ACCOUNT) -> AccountRepairRecord:
        return self.repairs().records[account]


def _thin_after_the_first_pass(site: FakeSite) -> Callable[[int], None]:
    whole = dict.fromkeys(site.stored, WHOLE)
    thin = dict(site.stored)

    def event(now: int) -> None:
        # Once each: what the service writes later (an adopt) is the service's to keep.
        if now == T0:
            site.stored.update(whole)
        elif now == T0 + SITE_S:
            site.stored.update(thin)

    return event


def _rig(tmp_path: Path, site: FakeSite | None = None, **settings: bool) -> Rig:
    chosen = site if site is not None else account_site()
    rig = Rig(site=chosen, settings=_settings(tmp_path, **settings))
    rig.events.append(_thin_after_the_first_pass(chosen))
    return rig


def _adopts(site: FakeSite) -> list[str]:
    return [request for request in site.requests if request.endswith("/stored-presets/adopt")]


def _bodies(notifier: SpyNotifier) -> list[str]:
    return [message.body for message in notifier.sent]


def _alerted_account_short(messages: list[Message]) -> bool:
    return any("account-short" in message.body for message in messages)


# --- repairs once, reports once, latches on a spread ----------------------------------------------


def test_a_serve_loop_repairs_once_and_reports_once_with_no_alert(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    notifier = rig.run(passes=6)
    assert rig.site.adopted == [(TARGET.ip, 3)]
    assert rig.record().result is RepairResult.HELD
    reported = [body for body in _bodies(notifier) if "Preset repairs:" in body]
    assert len(reported) == 1
    assert not _alerted_account_short(notifier.sent)
    assert rig.record().reported


def test_an_unverified_peer_is_judged_on_the_next_pass_and_latches_on_spread(tmp_path: Path) -> None:
    # The peer loses button 2 after the write: the next site pass judges it SPREAD and latches.
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    lost = presets_body(tuple(orion_preset(2, "https://other.example.com/live") if p.slot == 2 else p for p in SIX))

    def peer_changes(now: int) -> None:
        if now > REPAIR_AT:
            rig.site.speakers[PEER.ip].presets = lost

    rig.events.append(peer_changes)
    notifier = rig.run(passes=6)
    assert rig.record().result is RepairResult.SPREAD
    latch = rig.repairs().latch
    assert latch is not None
    assert latch.reason is LatchReason.SPREAD
    assert any("If you changed a preset yourself" in body for body in _bodies(notifier))
    assert rig.site.adopted == [(TARGET.ip, 3)]


# --- what never writes --------------------------------------------------------------------------


def test_disabled_repair_sends_no_write_request(tmp_path: Path) -> None:
    # Both dry runs are said false, so only the switch can hold the writes back.
    rig = _rig(tmp_path, enabled=False, live=True, master_dry=False)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    rig.run(passes=4)
    assert _adopts(rig.site) == []
    assert rig.repairs() == AccountRepairs.empty()


def test_dry_run_reports_the_plan_and_calls_no_writer(tmp_path: Path) -> None:
    rig = _rig(tmp_path, live=False)
    assert writer_for(rig.settings, transport=rig.site.transport()) is None
    assert account_repair_policy(rig.settings).dry_run
    notifier = rig.run(passes=4)
    assert _adopts(rig.site) == []
    assert rig.waited == []
    assert rig.record().result is RepairResult.DRY_RUN
    reports = [body.split("Preset repairs:", 1)[1] for body in _bodies(notifier) if "Preset repairs:" in body]
    assert any("nothing (dry run)" in report for report in reports)


def test_a_preset_repair_report_no_notifier_carries_is_settled_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(tmp_path, live=False)
    off = every_message({"ntfy": {"start": False, "repairs": False}})
    rig.settings = rig.settings.model_copy(update={"messages": off})
    notifier = rig.run(passes=4)
    assert not [body for body in _bodies(notifier) if "Preset repairs:" in body]
    record = rig.record()
    assert (record.result, record.reported) == (RepairResult.DRY_RUN, True)
    unsent = [r for r in caplog.records if "settled unsent" in r.getMessage()]
    said = f"account ...{ACCOUNT[-4:]} at {record.at}: dry-run"
    assert [r.getMessage() for r in unsent] == [
        f"pass: 1 preset repair report(s) settled unsent; no notifier carries repairs: {said}"
    ]
    assert unsent[0].__dict__["account_reports_unsent"] == [said]


def test_an_adopt_never_goes_to_a_speaker_that_did_not_answer(tmp_path: Path) -> None:
    # The target answers the pass's read and not the repair's re-read.
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    base = rig.site.transport()
    infos: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == TARGET.ip and request.url.path.endswith("/info") and rig.clock.now() == REPAIR_AT:
            infos.append(1)
            if len(infos) > 1:
                rig.site.speakers[TARGET.ip].reachable = False
        return base.handle_request(request)

    rig.transport = httpx2.MockTransport(handler)
    rig.run(passes=3)
    assert len(infos) > 1
    assert _adopts(rig.site) == []


# --- a pass killed in the settle, and a stop asked for in it --------------------------------------


def _kill(_seconds: float) -> None:
    raise SimulatedKill


def test_an_interrupted_repair_latches_and_the_next_pass_sends_nothing(tmp_path: Path) -> None:
    # The service ignores the adopt, so the fault still stands; the pass is killed in the settle.
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip)
    with pytest.raises(SimulatedKill):
        rig.run(passes=3, wait=_kill)
    assert ACCOUNT in rig.repairs().records
    assert rig.record().result is RepairResult.IN_PROGRESS
    assert rig.timers.running == 0
    assert rig.exits == []
    adopted = list(rig.site.adopted)
    assert adopted == [(TARGET.ip, 3)]
    rig.run(passes=3)
    assert rig.site.adopted == adopted
    latch = rig.repairs().latch
    assert latch is not None
    assert latch.reason is LatchReason.INTERRUPTED
    assert rig.record().result is RepairResult.INTERRUPTED


def test_a_stop_during_the_settle_still_waits_it_out(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    notifier = SpyNotifier("ntfy")
    stop = ClockedStop(rig.clock, waits=2)
    settled: list[float] = []

    def wait(seconds: float) -> None:
        stop.set()
        settled.append(seconds)

    rig.loop(notifier, wait=wait).run(stop)
    assert settled == [rig.settings.repair.settle_s]
    assert rig.record().result is RepairResult.NOT_VERIFIED
    assert rig.timers.running == 0


def test_the_loop_serve_builds_sleeps_the_settle_out_though_a_stop_came_in_it(tmp_path: Path) -> None:
    # The loop as serve_loop_builder wires it, with its own settle wait; the stop is asked for
    # as the adopt lands, so only a wait that ignores the stop takes the whole second.
    rig = _rig(tmp_path)
    short = rig.settings.model_copy(update={"repair": rig.settings.repair.model_copy(update={"settle_s": 1})})
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    stop = ClockedStop(rig.clock, waits=2)
    base = rig.site.transport()

    def handler(request: httpx2.Request) -> httpx2.Response:
        before = len(rig.site.adopted)
        response = base.handle_request(request)
        if len(rig.site.adopted) > before:
            stop.set()
        return response

    transport = httpx2.MockTransport(handler)
    opener = site_opener(transport=transport, clock=rig.clock)

    def open_site(settings: WatchdogSettings) -> AbstractContextManager[SiteAccess]:
        for event in rig.events:
            event(rig.clock.now())
        return opener(settings)

    build = serve_loop_builder(
        open_site=open_site,
        open_state_store=state_store_opener(clock=rig.clock),
        clock=rig.clock,
        deadline=ProcessDeadline(timers=rig.timers, exit_process=rig.exits.append, monotonic=rig.clock.monotonic),
        makers=ServeMakers(repair_writer=lambda chosen: writer_for(chosen, transport=transport)),
    )
    loop = build(short, notifiers=[SpyNotifier("ntfy")])
    started = time.monotonic()
    loop.run(stop)
    assert time.monotonic() - started >= 1.0
    assert rig.site.adopted == [(TARGET.ip, 3)]
    assert rig.record().result is RepairResult.NOT_VERIFIED


def test_a_repair_nobody_would_hear_of_pauses_while_serve_runs_and_goes_on_after_the_reset(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    settings = rig.settings.model_copy(update={"repair": rig.settings.repair.model_copy(update={"settle_s": 0})})
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    transport = rig.site.transport()
    opener = site_opener(transport=transport, clock=rig.clock)
    changes = SettingsFile(rig.store().path, clock=rig.clock)

    def silence(now: int) -> None:
        # Inside the first pass, long after the loop was built.
        if now == T0:
            changes.change("messages.ntfy.repairs", "never")

    rig.events.append(silence)

    def open_site(settings: WatchdogSettings) -> AbstractContextManager[SiteAccess]:
        for event in rig.events:
            event(rig.clock.now())
        return opener(settings)

    build = serve_loop_builder(
        open_site=open_site,
        open_state_store=state_store_opener(clock=rig.clock),
        clock=rig.clock,
        deadline=ProcessDeadline(timers=rig.timers, exit_process=rig.exits.append, monotonic=rig.clock.monotonic),
        makers=ServeMakers(repair_writer=lambda chosen: writer_for(chosen, transport=transport)),
    )
    build(settings, notifiers=[SpyNotifier("ntfy")]).run(ClockedStop(rig.clock, waits=5))
    assert rig.site.adopted == []
    changes.change("messages.ntfy.repairs", None)
    build(settings, notifiers=[SpyNotifier("ntfy")]).run(ClockedStop(rig.clock, waits=2))
    assert rig.site.adopted == [(TARGET.ip, 3)]


# --- one repair per pass --------------------------------------------------------------------------


def test_one_repair_per_pass_with_two_faulty_accounts(tmp_path: Path) -> None:
    site = account_site()
    first, _ = add_other_account(site)
    rig = _rig(tmp_path, site=site)
    rig.site.adopt(TARGET.ip)
    rig.site.adopt(first)
    rig.run(passes=3)
    assert len(rig.site.adopted) == 1
    accounts = {
        account for account, record in rig.repairs().records.items() if record.result is not RepairResult.DRY_RUN
    }
    assert len(accounts) == 1


def test_the_repair_pass_waits_the_settle_once(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    rig.run(passes=3)
    assert rig.waited == [rig.settings.repair.settle_s]
    assert rig.record().result is RepairResult.NOT_VERIFIED


# --- a deliberate delete is never reverted ------------------------------------------------------


def _without(*slots: int) -> bytes:
    return presets_body(tuple(p for p in SIX if p.slot not in slots))


def test_a_deliberate_delete_in_the_player_is_never_reverted(tmp_path: Path) -> None:
    # The player deletes button 3: the account's copy loses it first, the speakers 10 s later.
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})

    def speakers_follow(now: int) -> None:
        if now >= T0 + SITE_S + 10:
            for device in (TARGET, PEER):
                rig.site.speakers[device.ip].presets = _without(3)

    rig.events.append(speakers_follow)
    rig.run(passes=5)
    assert _adopts(rig.site) == []


def test_a_slot_deleted_beside_a_standing_confirmed_fault_is_never_written(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Button 3 is missing from the copy and confirmed; just before the repair would run, the
    # player deletes button 5: the copy loses it, the speakers follow 10 s after the recheck.
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip)
    thin_both = stored_body(orion_rows(3, 5))

    def delete_five(now: int) -> None:
        if now == REPAIR_AT:
            rig.site.stored.update(dict.fromkeys(rig.site.stored, thin_both))
        if now >= REPAIR_AT + 10:
            for device in (TARGET, PEER):
                rig.site.speakers[device.ip].presets = _without(5)

    rig.events.append(delete_five)
    with caplog.at_level("INFO", logger="soundtouch_watchdog.application.watch_pass"):
        rig.run(passes=5)
    young = [r.getMessage() for r in caplog.records if "(slot-not-confirmed)" in r.getMessage()]
    assert young
    assert all("button(s) 5 faulty" in message for message in young)
    assert rig.site.adopted == [(TARGET.ip, 3)]


# --- the lock and the deadline around a repairing pass ---------------------------------------------


def test_a_repairing_pass_waits_for_the_lock_bounded_and_runs_no_deadline_while_it_waits(tmp_path: Path) -> None:
    # The pass that adopts and settles holds the lock through both, under its running deadline;
    # every lock wait of the run, that pass's and its delivery re-lock's included, has a bound and
    # runs no deadline timer.
    rig = _rig(tmp_path)
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    events = rig.timers.events
    bounds: list[float | None] = []
    running_while_waiting: list[int] = []
    running_in_settle: list[int] = []

    def logged(store: FileStateStore) -> StateLock:
        @contextmanager
        def logged_lock(*, timeout_s: float | None) -> Generator[None]:
            events.append("lock wait")
            bounds.append(timeout_s)
            running_while_waiting.append(rig.timers.running)
            with store.lock(timeout_s=timeout_s):
                events.append("lock held")
                yield
            events.append("lock released")

        return logged_lock

    def settle(seconds: float) -> None:
        assert rig.site.adopted == [(TARGET.ip, 3)]
        events.append(f"settle {seconds:g}")
        running_in_settle.append(rig.timers.running)

    rig.run(passes=3, wait=settle, lock=logged)
    assert rig.site.adopted == [(TARGET.ip, 3)]
    assert running_in_settle == [1]
    assert bounds
    assert None not in bounds
    assert set(running_while_waiting) == {0}
    at = events.index(f"settle {rig.settings.repair.settle_s:g}")
    held = len(events[:at]) - 1 - events[:at][::-1].index("lock held")
    assert events[held - 1] == "lock wait"
    assert events[held + 1].startswith("timer start")
    assert "lock released" not in events[held:at]
    assert rig.timers.running == 0
    assert rig.exits == []
