"""The clock repair inside a watched pass: the real adapters, the in-process site and the real state file.

Every pass here runs through ``run_pass`` with the ``FakeSite``, a fixed clock per pass, the file
state store in ``tmp_path`` and a :class:`RecordingClockSetter` that stands in for ntpd over ssh: a
call that succeeds sets the fake speaker's clock to the pass's time, as ntpd would. A reset
speaker's clock reads ``RESET``; one that is right reads the pass's own time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx2
import pytest
from ssh_stand_in import KEY_CHANGED, write_program

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    ClockRepairSettings,
    Intervals,
    MessagesSettings,
    RepairSettings,
    SshSettings,
    StateSettings,
    Thresholds,
    WatchdogSettings,
    pass_config,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.clock import RecordingClockSetter, RecordingCommands
from soundtouch_watchdog.adapters.memory.serve import (
    ClockedStop,
    RecordingTimers,
    ServeDoubles,
    SimulatedKill,
    SpyNotifier,
)
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, FakeSpeaker, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.ssh import SpeakerShell
from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.clock_repair import ClockRepairPorts
from soundtouch_watchdog.application.install_ports import CommandResult
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.site import SiteAccess
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, PassPorts, run_pass
from soundtouch_watchdog.composition import build_testing, clock_setter_for
from soundtouch_watchdog.domain.ahead_note import AheadNote
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult, ClockSetAttempt
from soundtouch_watchdog.domain.clock_report import mark_reported, with_clock_reports
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Iterable
    from pathlib import Path

    from soundtouch_watchdog.application.ports import ClockSetter, StateStore

K = FindingKind
R = ClockRepairResult
NOW = 1_790_519_120
#: The clock of a speaker that lost power: 2000-01-01.
RESET = 946_684_800
TOLERANCE_S = 60
WINDOW_S = 3600
STEP_S = 600
ONE = "F0F000000003"
TWO = "F0F00000000D"
THREE = "F0F000000021"
REPAIR_LOGGER = "soundtouch_watchdog.application.clock_repair"
_NO_START = MessagesSettings.model_validate({"ntfy": {"start": False}})


def _clock_body(epoch: int) -> bytes:
    return f'<?xml version="1.0"?><clockTime utcTime="{epoch}"/>'.encode()


def _settings(
    tmp_path: Path,
    *,
    enabled: bool = True,
    dry_run: bool = False,
    kinds: tuple[FindingKind, ...] = (K.CLOCK_RESET,),
    budget_s: int = 150,
    messages: MessagesSettings = _NO_START,
    confirm_hold_s: int = 0,
    intervals: Intervals | None = None,
) -> WatchdogSettings:
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=TOLERANCE_S,
        # A repair's budget runs inside the pass deadline, so the deadline must leave room for it.
        intervals=intervals or Intervals(site_pass_s=STEP_S, pass_deadline_s=400),
        thresholds=Thresholds(clock_reset=1),
        alerts=AlertSettings(site="home", confirm_hold_s=confirm_hold_s),
        messages=messages,
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(
            enabled=enabled, dry_run=dry_run, kinds=kinds, window_s=WINDOW_S, repair_budget_s=budget_s
        ),
    )


@dataclass
class Rig:
    """One site, its settings and the wall time the next pass runs at."""

    site: FakeSite
    settings: WatchdogSettings
    monotonic: ManualMonotonic
    now: int = NOW
    advance_per_call_s: float = 0.0

    def setter(
        self,
        *,
        sources: tuple[str, ...] = ("pool.ntp.org",),
        returncodes: dict[str, int] | None = None,
        ends: dict[str, RunEnd] | None = None,
        call_budget_s: float = 30.0,
    ) -> RecordingClockSetter:
        """A setter whose successful calls set the speaker's clock to the pass's time.

        Every call, successful or not, takes ``advance_per_call_s`` on the monotonic clock.
        """
        return RecordingClockSetter(
            source_list=sources,
            returncodes=returncodes or {},
            ends=ends or {},
            call_budget_s=call_budget_s,
            on_set=self._ntpd_ran,
            tick=self._call_took_its_time,
        )

    def _ntpd_ran(self, ip: str, _source: str) -> None:
        self.site.speakers[ip].clock_time = _clock_body(self.now)

    def _call_took_its_time(self) -> None:
        self.monotonic.advance(self.advance_per_call_s)

    def reset_every_clock(self) -> None:
        for speaker in self.site.speakers.values():
            speaker.clock_time = _clock_body(RESET)

    def store(self) -> StateStore:
        return state_store_opener(clock=FixedClock(NOW))(self.settings, create=True)

    def run(
        self, setter: ClockSetter | None, *, at: int = NOW, transport: httpx2.MockTransport | None = None
    ) -> PassOutcome:
        self.now = at
        opener = site_opener(transport=transport or self.site.transport(), clock=FixedClock(at))
        ports = None if setter is None else ClockRepairPorts(setter=setter, monotonic=self.monotonic)
        with opener(self.settings) as access:
            return run_pass(
                access,
                self.store(),
                kind=PassKind.SITE,
                config=pass_config(self.settings, notifiers=("email",)),
                ports=PassPorts(clock_repair=ports),
            )

    def records(self) -> dict[str, ClockRepairRecord]:
        store = self.store()
        with store.lock():
            return dict(store.load().clock_repairs)

    def reports_delivered(self, outcome: PassOutcome) -> None:
        """Mark the reports ``outcome`` owed as a notifier took them, as serve's delivery record does.

        ``run_pass`` alone delivers nothing, and a speaker whose last report is owed is not tried
        again, so a test of the next pass's attempt states the delivery in between.
        """
        store = self.store()
        keys = [report.key for report in outcome.clock_reports]
        with store.lock():
            state = store.load()
            store.save(replace(state, clock_repairs=mark_reported(state.clock_repairs, keys)))


def _rig(site: FakeSite, settings: WatchdogSettings) -> Rig:
    rig = Rig(site=site, settings=settings, monotonic=ManualMonotonic())
    rig.reset_every_clock()
    return rig


def _clock_alerts(outcome: PassOutcome) -> set[str]:
    return {key.subject for key in outcome.folded.alerts if key.kind is K.CLOCK_RESET}


def _clock_findings(outcome: PassOutcome) -> set[str]:
    return {finding.subject for finding in outcome.findings if finding.kind is K.CLOCK_RESET}


def _add_third_speaker(site: FakeSite) -> None:
    first = site.speakers["192.0.2.11"]
    site.add_speaker(
        "192.0.2.13",
        FakeSpeaker(
            device_id=THREE,
            name="Speaker 3",
            info=first.info.replace(ONE.encode(), THREE.encode()),
            presets=first.presets,
            sources=first.sources,
            now_playing=first.now_playing,
            clock_time=_clock_body(RESET),
        ),
    )


# --- one reset speaker ----------------------------------------------------------------------------


def test_a_reset_clock_is_set_verified_and_raises_no_alert(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    setter = rig.setter(sources=("ntp.example",))
    with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
        outcome = rig.run(setter)
    assert setter.calls == [("192.0.2.11", "ntp.example"), ("192.0.2.12", "ntp.example")]
    assert _clock_findings(outcome) == set()
    assert _clock_alerts(outcome) == set()
    record = rig.records()[ONE]
    assert record == ClockRepairRecord(
        at=NOW,
        result=R.HELD,
        clock_before=RESET,
        source="ntp.example",
        clock_after=NOW,
        detail=record.detail,
        reported=False,
    )
    lines = [r for r in caplog.records if r.name == REPAIR_LOGGER]
    assert [(r.__dict__["clock_repair_device"], r.__dict__["clock_repair_result"]) for r in lines] == [
        (ONE, "held"),
        (TWO, "held"),
    ]


def test_the_first_source_that_answers_wins(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    setter = rig.setter(sources=("a.example", "b.example", "c.example"), returncodes={"a.example": 1})
    rig.run(setter)
    assert [source for ip, source in setter.calls if ip == "192.0.2.11"] == ["a.example", "b.example"]
    assert rig.records()[ONE].source == "b.example"
    assert rig.records()[ONE].result is R.HELD


def test_when_every_source_fails_the_record_says_no_source_answered_and_the_alert_stands(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    setter = rig.setter(sources=("a.example", "b.example"), returncodes={"a.example": 1, "b.example": 1})
    outcome = rig.run(setter)
    assert rig.records()[ONE].result is R.NO_SOURCE_ANSWERED
    assert rig.records()[ONE].source is None
    assert _clock_alerts(outcome) == {ONE, TWO}


def test_a_set_whose_verify_read_returns_no_clock_is_not_verified_and_the_alert_stands(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    setter = rig.setter()

    def unreadable_after(ip: str, _source: str) -> None:
        # ntpd said it set the clock, but the verify read gets no clock back.
        rig.site.speakers[ip].clock_time = b"<not a clock"

    setter.on_set = unreadable_after
    outcome = rig.run(setter)
    record = rig.records()[ONE]
    assert (record.result, record.source, record.clock_after) == (R.NOT_VERIFIED, "pool.ntp.org", None)
    # Only a repair that held replaces the clock the pass judges: an unread verify must not hide the reset.
    assert _clock_findings(outcome) == {ONE, TWO}
    assert _clock_alerts(outcome) == {ONE, TWO}


def test_a_set_whose_verify_read_is_still_wrong_did_not_hold_and_the_alert_stands(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    setter = rig.setter()
    # ntpd said it set the clock, and the speaker still reads its reset clock.
    setter.on_set = None
    outcome = rig.run(setter)
    record = rig.records()[ONE]
    assert (record.result, record.source, record.clock_after) == (R.DID_NOT_HOLD, "pool.ntp.org", RESET)
    assert _clock_findings(outcome) == {ONE, TWO}
    assert _clock_alerts(outcome) == {ONE, TWO}


def test_when_ssh_never_gets_in_the_record_says_not_connected_and_the_next_pass_tries_again(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    failing = {"a.example": 255, "b.example": 124}
    first = rig.setter(sources=("a.example", "b.example"), returncodes=failing, ends={"b.example": RunEnd.TIMED_OUT})
    rig.reports_delivered(rig.run(first))
    assert rig.records()[ONE].result is R.NOT_CONNECTED
    second = rig.setter(sources=("a.example",))
    rig.run(second, at=NOW + STEP_S)
    assert ("192.0.2.11", "a.example") in second.calls
    assert rig.records()[ONE].result is R.HELD


#: How a call ends when the local ssh never ran, with the exit code its runner reports beside it.
_NOT_STARTABLE = (126, RunEnd.NOT_STARTABLE)
_NOT_FOUND = (127, RunEnd.NOT_FOUND)
_SSH_FAILED = (255, RunEnd.EXITED)


@pytest.mark.parametrize(
    "failing",
    [
        pytest.param({"a.example": _NOT_STARTABLE, "b.example": _NOT_STARTABLE}, id="ssh-cannot-be-started"),
        pytest.param({"a.example": _NOT_FOUND, "b.example": _NOT_FOUND}, id="ssh-not-found"),
        pytest.param({"a.example": _NOT_STARTABLE, "b.example": _SSH_FAILED}, id="cannot-be-started-then-ssh-failed"),
    ],
)
def test_when_ssh_never_started_the_record_says_not_connected_and_the_next_pass_tries_again(
    home_site: FakeSite, tmp_path: Path, failing: dict[str, tuple[int, RunEnd]]
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    returncodes = {source: code for source, (code, _end) in failing.items()}
    ends = {source: end for source, (_code, end) in failing.items()}
    first = rig.setter(sources=("a.example", "b.example"), returncodes=returncodes, ends=ends)
    rig.reports_delivered(rig.run(first))
    assert rig.records()[ONE].result is R.NOT_CONNECTED
    second = rig.setter(sources=("a.example",))
    rig.run(second, at=NOW + STEP_S)
    assert ("192.0.2.11", "a.example") in second.calls
    assert rig.records()[ONE].result is R.HELD


@pytest.mark.parametrize(("later_s", "tried"), [(WINDOW_S - 1, False), (WINDOW_S, True)])
def test_inside_the_window_nothing_is_sent(home_site: FakeSite, tmp_path: Path, later_s: int, tried: bool) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    rig.reports_delivered(rig.run(rig.setter()))
    rig.reset_every_clock()
    again = rig.setter()
    outcome = rig.run(again, at=NOW + later_s)
    assert bool(again.calls) is tried
    assert (_clock_alerts(outcome) == set()) is tried


def test_a_clock_already_right_on_the_re_read_is_not_touched(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    inner = home_site.transport()

    def handle(request: httpx2.Request) -> httpx2.Response:
        # The pass's read finds the clock reset; something sets it right before the re-read.
        response = inner.handle_request(request)
        if request.url.path == "/clockTime":
            home_site.speakers[request.url.host].clock_time = _clock_body(NOW)
        return response

    setter = rig.setter()
    rig.run(setter, transport=httpx2.MockTransport(handle))
    assert setter.calls == []
    assert rig.records() == {}


@pytest.mark.parametrize("with_setter", [True, False], ids=["setter given", "no setter"])
def test_a_dry_run_sends_nothing_and_records_once_per_window(
    home_site: FakeSite, tmp_path: Path, with_setter: bool
) -> None:
    rig = _rig(home_site, _settings(tmp_path, dry_run=True))
    setter = rig.setter()
    outcome = rig.run(setter if with_setter else None)
    first = rig.records()[ONE]
    assert first.result is R.DRY_RUN
    assert first.detail.startswith("would run ")
    assert first.reported is False
    assert _clock_alerts(outcome) == {ONE, TWO}
    # Delivered, so only the dry run's window holds the speaker back: inside it nothing is recorded.
    rig.reports_delivered(outcome)
    rig.run(setter if with_setter else None, at=NOW + STEP_S)
    assert rig.records()[ONE] == replace(first, reported=True)
    # At the window's end the next dry run is recorded, for its own attempt.
    rig.run(setter if with_setter else None, at=NOW + WINDOW_S)
    again = rig.records()[ONE]
    assert (again.result, again.at, again.reported) == (R.DRY_RUN, NOW + WINDOW_S, False)
    assert setter.calls == []


#: A repair on for another kind only: wedged, which needs a confirm hold (every kind but the clock does).
OTHER_KIND = (K.WEDGED,)


def test_a_disabled_repair_sends_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path, enabled=False))
    setter = rig.setter()
    outcome = rig.run(setter)
    assert setter.calls == []
    assert rig.records() == {}
    assert _clock_alerts(outcome) == {ONE, TWO}


def test_a_repair_on_for_another_kind_only_sends_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    # The confirm hold that kind needs holds the alert for one pass; neither pass sets a clock.
    rig = _rig(home_site, _settings(tmp_path, kinds=OTHER_KIND, confirm_hold_s=1))
    setter = rig.setter()
    rig.run(setter)
    outcome = rig.run(setter, at=NOW + STEP_S)
    assert setter.calls == []
    assert rig.records() == {}
    assert _clock_alerts(outcome) == {ONE, TWO}


def test_a_killed_attempt_is_interrupted_reported_held_for_its_window_and_then_tried_again(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    killed = rig.setter()

    def kill(_ip: str, _source: str) -> None:
        raise SimulatedKill

    killed.on_set = kill
    with pytest.raises(SimulatedKill):
        rig.run(killed)
    assert rig.records()[ONE].result is R.IN_PROGRESS
    after = rig.setter()
    interrupted = rig.run(after, at=NOW + STEP_S)
    assert rig.records()[ONE].result is R.INTERRUPTED
    assert rig.records()[ONE].at == NOW
    assert ("192.0.2.11", "pool.ntp.org") not in after.calls
    assert ONE in {report.device_id for report in interrupted.clock_reports}
    # Delivered, so only the killed attempt's window holds the speaker back, up to its end.
    rig.reports_delivered(interrupted)
    inside = rig.setter()
    rig.run(inside, at=NOW + WINDOW_S - 1)
    assert ("192.0.2.11", "pool.ntp.org") not in inside.calls
    retried = rig.setter()
    rig.run(retried, at=NOW + WINDOW_S)
    assert ("192.0.2.11", "pool.ntp.org") in retried.calls
    assert rig.records()[ONE].result is R.HELD


# --- several speakers ------------------------------------------------------------------------------


def test_three_reset_speakers_are_all_repaired_in_one_pass(home_site: FakeSite, tmp_path: Path) -> None:
    _add_third_speaker(home_site)
    rig = _rig(home_site, _settings(tmp_path))
    setter = rig.setter()
    outcome = rig.run(setter)
    assert sorted(ip for ip, _ in setter.calls) == ["192.0.2.11", "192.0.2.12", "192.0.2.13"]
    assert {device: record.result for device, record in rig.records().items()} == {
        ONE: R.HELD,
        TWO: R.HELD,
        THREE: R.HELD,
    }
    assert _clock_findings(outcome) == set()


def _budget_rig(site: FakeSite, tmp_path: Path) -> Rig:
    """A rig whose 100 s budget covers one 50 s call and its 30 s verify read: after the first call,
    50 s are left, short of another call and its verify read."""
    rig = _rig(site, _settings(tmp_path, budget_s=100))
    rig.advance_per_call_s = 50.0
    return rig


def test_the_budget_stops_further_speakers(home_site: FakeSite, tmp_path: Path) -> None:
    _add_third_speaker(home_site)
    rig = _budget_rig(home_site, tmp_path)
    setter = rig.setter(call_budget_s=50.0)
    rig.run(setter)
    assert [ip for ip, _ in setter.calls] == ["192.0.2.11"]
    records = rig.records()
    assert records[ONE].result is R.HELD
    # The budget never reached these two: no record, not even the write-ahead one (Q4).
    assert TWO not in records
    assert THREE not in records


def test_a_speaker_the_budget_never_reached_is_tried_on_the_next_pass(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _budget_rig(home_site, tmp_path)
    rig.run(rig.setter(call_budget_s=50.0))
    assert TWO not in rig.records()
    rig.reset_every_clock()
    later = rig.setter(call_budget_s=50.0)
    rig.run(later, at=NOW + STEP_S)
    # ONE held last pass and sits in its window; TWO, never tried, is tried now.
    assert later.calls == [("192.0.2.12", "pool.ntp.org")]
    assert rig.records()[TWO].result is R.HELD


def test_a_budget_stop_after_only_ssh_failures_is_not_connected_and_retried_next_pass(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _budget_rig(home_site, tmp_path)
    failing = rig.setter(sources=("a.example", "b.example"), returncodes={"a.example": 255}, call_budget_s=50.0)
    rig.reports_delivered(rig.run(failing))
    assert failing.calls == [("192.0.2.11", "a.example")]
    record = rig.records()[ONE]
    assert record.result is R.NOT_CONNECTED
    assert "budget" in record.detail
    assert "ran out" in record.detail
    later = rig.setter(sources=("a.example",), call_budget_s=50.0)
    rig.run(later, at=NOW + STEP_S)
    assert ("192.0.2.11", "a.example") in later.calls
    assert rig.records()[ONE].result is R.HELD


def test_a_budget_stop_after_ntpd_ran_is_no_time_and_keeps_its_window(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _budget_rig(home_site, tmp_path)
    # rc 1: ssh got in and ntpd ran, but found no time; the budget then runs out before b.example.
    scripted = {"a.example": 1, "b.example": 1}
    rig.reports_delivered(
        rig.run(rig.setter(sources=("a.example", "b.example"), returncodes=scripted, call_budget_s=50.0))
    )
    record = rig.records()[ONE]
    assert record.result is R.NO_TIME
    assert "ran out" in record.detail
    inside = rig.setter(sources=("a.example",), call_budget_s=50.0)
    rig.run(inside, at=NOW + STEP_S)
    assert ("192.0.2.11", "a.example") not in inside.calls
    after = rig.setter(sources=("a.example",), call_budget_s=50.0)
    rig.run(after, at=NOW + WINDOW_S)
    assert ("192.0.2.11", "a.example") in after.calls


#: How long each clock read takes in the slow-read tests: the default speaker budget, its bound.
READ_S = 30.0


def _slow_clock_reads(rig: Rig) -> httpx2.MockTransport:
    """The site, where every clock read spends READ_S on the repair budget's clock."""
    inner = rig.site.transport()

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/clockTime":
            rig.monotonic.advance(READ_S)
        return inner.handle_request(request)

    return httpx2.MockTransport(handle)


def test_a_dry_run_stops_before_a_re_read_the_budget_cannot_cover(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _add_third_speaker(home_site)
    rig = _rig(home_site, _settings(tmp_path, dry_run=True, budget_s=80))
    with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
        rig.run(rig.setter(), transport=_slow_clock_reads(rig))
    # Two 30 s re-reads fit the 80 s budget; a third would end past it, so it is never started.
    assert {device: record.result for device, record in rig.records().items()} == {ONE: R.DRY_RUN, TWO: R.DRY_RUN}
    # The pass read three clocks before the step began; the step spent the rest, inside its budget.
    spent_s = rig.monotonic() - 3 * READ_S
    assert spent_s == 2 * READ_S
    [warned] = [r for r in caplog.records if r.name == REPAIR_LOGGER and r.levelno == logging.WARNING]
    assert THREE in warned.getMessage()
    # A journal query selects by this text.
    assert warned.__dict__["clock_repair_stopped_before"] == "a clock read"


@pytest.mark.parametrize(
    ("call_s", "sources_s", "budget_s", "started"),
    [
        (70.0, 0.0, 100, True),
        (70.0, 0.0, 99, False),
        (65.0, 5.0, 100, True),
        (65.0, 5.0, 99, False),
    ],
    ids=["call-and-verify-fit", "verify-would-pass-it", "with-the-gateway-lookup", "gateway-lookup-would-pass-it"],
)
def test_a_live_speaker_starts_only_while_its_call_gateway_lookup_and_verify_read_fit(
    home_site: FakeSite,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    call_s: float,
    sources_s: float,
    budget_s: int,
    started: bool,
) -> None:
    rig = _rig(home_site, _settings(tmp_path, budget_s=budget_s))
    setter = rig.setter(call_budget_s=call_s)
    setter.sources_budget_s = sources_s
    with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
        rig.run(setter)
    assert (("192.0.2.11", "pool.ntp.org") in setter.calls) is started
    assert (ONE in rig.records()) is started
    warnings = [r for r in caplog.records if r.name == REPAIR_LOGGER and r.levelno == logging.WARNING]
    stopped_before = [r.__dict__["clock_repair_stopped_before"] for r in warnings]
    assert stopped_before == ([] if started else ["the gateway lookup, one ssh call and the verify read"])


def test_a_gateway_lookup_that_overran_its_bound_still_leaves_the_speaker_its_first_try(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The first try was reserved before the write-ahead record, so a lookup that took longer than
    # its own bound cannot stop the step before any try: there would be no attempt to judge.
    rig = _rig(home_site, _settings(tmp_path, budget_s=100))
    setter = rig.setter()
    setter.sources_budget_s = 5.0
    setter.on_sources = lambda: rig.monotonic.advance(60.0)
    rig.run(setter)
    assert ("192.0.2.11", "pool.ntp.org") in setter.calls
    assert rig.records()[ONE].result is R.HELD


def test_a_further_source_is_not_tried_when_its_call_and_the_verify_read_would_pass_the_budget(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # 120 s: the first 50 s call and its verify read fit; after it 70 s are left, short of 80.
    rig = _rig(home_site, _settings(tmp_path, budget_s=120))
    rig.advance_per_call_s = 50.0
    setter = rig.setter(sources=("a.example", "b.example"), returncodes={"a.example": 1}, call_budget_s=50.0)
    rig.run(setter)
    assert setter.calls == [("192.0.2.11", "a.example")]
    assert rig.records()[ONE].result is R.NO_TIME


# --- the read path and the wiring --------------------------------------------------------------------


def test_nothing_on_the_read_path_can_set_a_clock(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    opener = site_opener(transport=home_site.transport(), clock=FixedClock(NOW))
    with opener(rig.settings) as access:
        assert not any(hasattr(getattr(access, f.name), "set_from") for f in fields(SiteAccess))
    # A pass given no setter (live repair switched on) plans nothing it cannot run, records nothing.
    outcome = rig.run(None)
    assert rig.records() == {}
    assert _clock_alerts(outcome) == {ONE, TWO}


def test_serve_hands_its_clock_setter_to_every_pass(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    setter = rig.setter()
    clock = FakeClock(NOW)
    store = rig.store()
    opener = site_opener(transport=home_site.transport(), clock=clock)
    ports = ServePorts(
        open_site=lambda: opener(rig.settings),
        store=store,
        notifiers=(SpyNotifier("ntfy"),),
        clock=clock,
        clock_setter=setter,
    )
    deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=lambda _code: None, monotonic=rig.monotonic)
    loop = ServeLoop(ports, serve_config(rig.settings, notifiers=["ntfy"]), seams=ServeSeams(deadline=deadline))
    loop.run(ClockedStop(clock, waits=0))
    assert {ip for ip, _ in setter.calls} == {"192.0.2.11", "192.0.2.12"}
    assert rig.records()[ONE].result is R.HELD


def test_the_composition_root_wires_a_live_clock_repair_into_serve(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))

    def ntpd_ran(ip: str, _source: str) -> None:
        home_site.speakers[ip].clock_time = _clock_body(NOW)

    setter = RecordingClockSetter(on_set=ntpd_ran)
    services = build_testing(site=home_site, now=NOW, doubles=ServeDoubles(clock_setter=setter))
    loop = services.serve_loop(rig.settings, notifiers=(SpyNotifier("ntfy"),))
    loop.run(ClockedStop(FakeClock(NOW), waits=0))
    assert {ip for ip, _ in setter.calls} == {"192.0.2.11", "192.0.2.12"}
    assert rig.records()[ONE].result is R.HELD
    # The known_hosts the real setter keeps lives beside the state file serve writes.
    assert setter.made_for == [state_file(rig.settings.state).parent]


#: The seven message switches older than ``repairs``, all off, with ``start`` among them.
_SEVEN_OFF = MessagesSettings.model_validate(
    {
        "ntfy": dict.fromkeys(
            (
                "start",
                "corrupt_state",
                "alerts",
                "recoveries",
                "first_pass_summary",
                "failing_passes",
                "passes_complete_again",
            ),
            False,
        )
    }
)


@pytest.mark.parametrize(("enabled", "warned"), [(False, True), (True, False)], ids=["repair-off", "clock-dry-run"])
def test_serve_warns_it_sends_nothing_only_while_no_clock_repair_can_report(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, *, enabled: bool, warned: bool
) -> None:
    rig = _rig(home_site, _settings(tmp_path, enabled=enabled, dry_run=True, messages=_SEVEN_OFF))
    loop = build_testing(site=home_site, now=NOW).serve_loop(rig.settings, notifiers=(SpyNotifier("ntfy"),))
    with caplog.at_level(logging.INFO):
        loop.run(ClockedStop(FakeClock(NOW), waits=0))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "[watchdog.messages]" in r.getMessage()]
    assert len(warnings) == (1 if warned else 0)


@pytest.mark.parametrize(
    ("enabled", "dry_run", "kinds", "builds"),
    [
        (True, False, (K.CLOCK_RESET,), True),
        (True, True, (K.CLOCK_RESET,), False),
        (False, False, (K.CLOCK_RESET,), False),
        (True, False, OTHER_KIND, False),
    ],
    ids=["live", "dry run", "disabled", "clock-reset not in kinds"],
)
def test_composition_builds_the_ssh_setter_only_for_a_live_clock_repair(
    tmp_path: Path, enabled: bool, dry_run: bool, kinds: tuple[FindingKind, ...], builds: bool
) -> None:
    hold = 1 if kinds == OTHER_KIND else 0
    settings = _settings(tmp_path, enabled=enabled, dry_run=dry_run, kinds=kinds, confirm_hold_s=hold)
    setter = clock_setter_for(settings, speaker_shell=SpeakerShell(settings.ssh, state_dir=tmp_path))
    assert isinstance(setter, SshClockSetter) is builds
    assert (setter is None) is not builds


@pytest.mark.os_linux
def test_serve_builds_one_shell_with_the_configured_ssh_login_and_the_clock_setter_runs_through_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # A real stand-in ssh writes down the words it was started with: the login is read where ssh gets it.
    words = tmp_path / "words"
    stand_in = tmp_path / "ssh"
    write_program(stand_in, f'echo "$@" > {words}')
    settings = _settings(tmp_path).model_copy(update={"ssh": SshSettings(user="admin", binary=str(stand_in))})
    recording = RecordingClockSetter()
    build_testing(site=home_site, now=NOW, doubles=ServeDoubles(clock_setter=recording)).serve_loop(
        settings, notifiers=(SpyNotifier("ntfy"),)
    )
    [shell] = recording.shells
    assert shell.known_hosts == state_file(settings.state).parent / "known_hosts"
    setter = clock_setter_for(settings, speaker_shell=shell)
    assert setter is not None
    assert setter.set_from("192.0.2.11", "192.0.2.1").ok
    said = words.read_text(encoding="utf-8")
    assert said.endswith("admin@192.0.2.11 ntpd -q -n -p 192.0.2.1\n")
    assert f'UserKnownHostsFile="{shell.known_hosts}"' in said


def test_serve_starts_with_a_state_directory_ssh_cannot_use_while_nothing_runs_ssh(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The settings refuse such a directory only while something runs ssh; serve's one shell must
    # not refuse it earlier, at its start.
    settings = _settings(tmp_path, enabled=False).model_copy(
        update={"state": StateSettings(directory=str(tmp_path / "100%"))}
    )
    recording = RecordingClockSetter()
    loop = build_testing(site=home_site, now=NOW, doubles=ServeDoubles(clock_setter=recording)).serve_loop(
        settings, notifiers=(SpyNotifier("ntfy"),)
    )
    loop.run(ClockedStop(FakeClock(NOW), waits=0))
    [shell] = recording.shells
    refused = shell.run(SpeakerAddress("192.0.2.11"), "true", timeout_s=5)
    assert (refused.end, "percent sign" in refused.detail) == (RunEnd.NOT_STARTABLE, True)


# --- a report owed holds the speaker back (owner's decision, rank 29 task 7) -------------------------


@dataclass
class Served:
    """What a serve run did: the wall time of every ssh call and of every message ntfy was given.

    Attributes:
        attempts: The wall time of each ssh call, in order.
        sends: The wall time of each message ntfy was given, in order; every pass here sends one.
        owed_at_send: The stored record of speaker ONE at each send: its start and whether it was
            reported, as the pass saved it before the delivery.
        ntfy: The notifier, with every message it was given.
    """

    attempts: list[int]
    sends: list[int]
    owed_at_send: list[tuple[int, bool]]
    ntfy: SpyNotifier


def _serve(rig: Rig, setter: RecordingClockSetter, *, passes: int, fails_on: frozenset[int] = frozenset()) -> Served:
    """Run serve for ``passes`` passes with ntfy, which fails its sends numbered in ``fails_on`` (1 first)."""
    clock = FakeClock(NOW)
    store = rig.store()
    ntfy = SpyNotifier("ntfy")
    served = Served(attempts=[], sends=[], owed_at_send=[], ntfy=ntfy)
    setter.tick = lambda: served.attempts.append(clock.now())

    def on_send(_message: object) -> None:
        served.sends.append(clock.now())
        with store.lock():
            record = store.load().clock_repairs[ONE]
        served.owed_at_send.append((record.at, record.reported))
        ntfy.fails_with = "refused" if len(ntfy.sent) in fails_on else None

    ntfy.on_send = on_send
    opener = site_opener(transport=rig.site.transport(), clock=clock)
    ports = ServePorts(
        open_site=lambda: opener(rig.settings),
        store=store,
        notifiers=(ntfy,),
        clock=clock,
        clock_setter=setter,
    )
    deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=lambda _code: None, monotonic=rig.monotonic)
    loop = ServeLoop(ports, serve_config(rig.settings, notifiers=["ntfy"]), seams=ServeSeams(deadline=deadline))
    loop.run(ClockedStop(clock, waits=passes - 1))
    return served


def _never_gets_in(rig: Rig) -> RecordingClockSetter:
    # not-connected starts no window, so only an owed report can keep the next pass from trying.
    return rig.setter(sources=("a.example",), returncodes={"a.example": 255})


def test_a_report_delivered_in_its_own_pass_lets_the_next_pass_try_again(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    served = _serve(rig, _never_gets_in(rig), passes=2)
    [first] = served.sends
    assert "Clock repairs:" in served.ntfy.sent[0].body
    assert served.owed_at_send == [(first, False)]
    # The pass that tried delivered its own report, so the next pass tried again; that repeat is
    # inside the window of the report just sent, so it is only logged and sends nothing.
    assert sorted(set(served.attempts)) == [first, first + STEP_S]
    assert rig.records()[ONE].at == first + STEP_S
    assert rig.records()[ONE].reported


def test_an_undelivered_report_holds_the_speaker_until_a_pass_delivers_it(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    served = _serve(rig, _never_gets_in(rig), passes=3, fails_on=frozenset({1}))
    first, second = served.sends
    third = second + STEP_S
    # Pass 2 tried nothing: pass 1's report was still owed, and pass 2 delivered it. Pass 3 tried
    # again; inside the window of the report pass 2 delivered, that repeat is only logged.
    assert second not in served.attempts
    assert sorted(set(served.attempts)) == [first, third]
    assert served.owed_at_send[1] == (first, False)
    assert rig.records()[ONE].at == third
    assert rig.records()[ONE].reported


def test_a_report_no_notifier_carries_never_holds_the_speaker(home_site: FakeSite, tmp_path: Path) -> None:
    off = MessagesSettings.model_validate({"ntfy": {"start": False, "repairs": False}})
    rig = _rig(home_site, _settings(tmp_path, messages=off))
    served = _serve(rig, _never_gets_in(rig), passes=3)
    # Settled at once in every pass, so every pass tried: three distinct attempt times.
    assert len(set(served.attempts)) == 3
    assert not [m for m in served.ntfy.sent if "Clock repairs:" in m.body]
    assert rig.records()[ONE].reported


# --- a not-connected repeat is reported once per window (owner 2026-10-21, O1) ----------------------


def _owed(outcome: PassOutcome) -> list[tuple[str, int]]:
    return [(report.device_id, report.record.at) for report in outcome.clock_reports if report.device_id == ONE]


def test_a_speaker_ssh_never_reaches_is_retried_every_pass_and_reported_once_per_window(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    first = rig.run(_never_gets_in(rig))
    assert _owed(first) == [(ONE, NOW)]
    rig.reports_delivered(first)
    for later in (STEP_S, WINDOW_S - 1):
        again = _never_gets_in(rig)
        with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
            outcome = rig.run(again, at=NOW + later)
        # Tried again every pass, logged every time, and not reported: nothing is owed.
        assert ("192.0.2.11", "a.example") in again.calls
        assert _owed(outcome) == []
        assert rig.records()[ONE].at == NOW + later
        [logged] = [r for r in caplog.records if r.name == REPAIR_LOGGER and r.__dict__["clock_repair_device"] == ONE]
        assert logged.__dict__["clock_repair_result"] == "not-connected"
        assert logged.__dict__["clock_repair_report_owed"] is False
        assert "not reported" in logged.getMessage()
        caplog.clear()
    # A window after the last report, the next one is reported again.
    outcome = rig.run(_never_gets_in(rig), at=NOW + WINDOW_S)
    assert _owed(outcome) == [(ONE, NOW + WINDOW_S)]


def test_a_speaker_a_pass_missed_is_still_reported_once_per_window(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    first = rig.run(_never_gets_in(rig))
    assert _owed(first) == [(ONE, NOW)]
    rig.reports_delivered(first)
    # Its clock never was right, so it has no last-known-good and only the listing names it.
    home_site.list_only("192.0.2.12")
    missed = _never_gets_in(rig)
    rig.run(missed, at=NOW + STEP_S)
    assert [ip for ip, _source in missed.calls] == ["192.0.2.12"], "the pass still read the speaker"
    home_site.list_only("192.0.2.11", "192.0.2.12")
    for later in (2 * STEP_S, WINDOW_S - 1):
        outcome = rig.run(_never_gets_in(rig), at=NOW + later)
        assert rig.records()[ONE].at == NOW + later, "tried again"
        assert _owed(outcome) == [], f"reported again {later} s after the last report"
    assert _owed(rig.run(_never_gets_in(rig), at=NOW + WINDOW_S)) == [(ONE, NOW + WINDOW_S)]


@pytest.mark.parametrize("gone_s", [WINDOW_S - 1, WINDOW_S])
def test_a_departed_speaker_s_not_connected_record_goes_a_window_after_its_report(
    home_site: FakeSite, tmp_path: Path, gone_s: int
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    rig.reports_delivered(rig.run(_never_gets_in(rig)))
    home_site.list_only("192.0.2.12")
    rig.run(_never_gets_in(rig), at=NOW + gone_s)
    assert (ONE in rig.records()) is (gone_s < WINDOW_S)


@pytest.mark.parametrize(
    ("returncodes", "result"),
    [({}, R.HELD), ({"a.example": 1}, R.NO_SOURCE_ANSWERED)],
    ids=["a-success", "another-result"],
)
def test_after_a_reported_not_connected_attempt_another_result_is_reported_at_once(
    home_site: FakeSite, tmp_path: Path, returncodes: dict[str, int], result: ClockRepairResult
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    rig.reports_delivered(rig.run(_never_gets_in(rig)))
    outcome = rig.run(rig.setter(sources=("a.example",), returncodes=returncodes), at=NOW + STEP_S)
    assert rig.records()[ONE].result is result
    assert _owed(outcome) == [(ONE, NOW + STEP_S)]


@dataclass
class StderrClockSetter(RecordingClockSetter):
    """A recording setter whose failed calls print a long stderr, as a chatty ssh or ntpd does."""

    def set_from(self, ip: str, source: str) -> ClockSetAttempt:
        """Answer as scripted, a failure with 1000 characters of stderr."""
        attempt = super().set_from(ip, source)
        return attempt if attempt.ok else replace(attempt, detail=f"{source} said: " + "x" * 1000)


def test_every_source_s_exit_status_survives_in_the_report(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    scripted = {"a.example": 1, "b.example": 2, "192.0.2.1": 3, "pool.ntp.org": 4}
    setter = StderrClockSetter(source_list=tuple(scripted), returncodes=scripted)
    served = _serve(rig, setter, passes=1)
    [report] = [m.body for m in served.ntfy.sent if "Clock repairs:" in m.body]
    for source, returncode in scripted.items():
        # One report per reset speaker (ONE and TWO), each naming every source with its status.
        assert report.count(f"{source} rc {returncode}") == 2, (source, report)


@dataclass
class HostKeyChangedSetter(RecordingClockSetter):
    """A recording setter whose failed calls run through the real ssh setter, whose ssh says the host key changed.

    Attributes:
        real: The ssh setter the failed calls go through, its ssh answering as a changed host key.
    """

    real: SshClockSetter | None = None

    def set_from(self, ip: str, source: str) -> ClockSetAttempt:
        """Answer as scripted; a failure with the real setter's attempt."""
        attempt = super().set_from(ip, source)
        if attempt.ok or self.real is None:
            return attempt
        return self.real.set_from(ip, source)


def test_a_changed_host_key_keeps_its_fix_whole_in_the_report(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    state_dir = tmp_path / "state"
    ssh = RecordingCommands(answers={"ssh": CommandResult(returncode=255, stderr=KEY_CHANGED)})
    sources = ("192.0.2.1", "198.51.100.7", "pool.ntp.org")
    setter = HostKeyChangedSetter(
        source_list=sources,
        returncodes=dict.fromkeys(sources, 255),
        real=SshClockSetter(
            ClockRepairSettings(), speaker_shell=SpeakerShell(SshSettings(), state_dir=state_dir, run=ssh)
        ),
    )
    served = _serve(rig, setter, passes=1)
    [report] = [m.body for m in served.ntfy.sent if "Clock repairs:" in m.body]
    tried_ips = sorted({ip for ip, _ in setter.calls})
    assert tried_ips == ["192.0.2.11", "192.0.2.12"]
    for ip in tried_ips:
        assert f"ssh-keygen -R {ip} -f {state_dir / 'known_hosts'}" in report, report
    for source in sources:
        assert report.count(f"{source} rc 255") == 2, (source, report)
    # With room to spare, Tried: says why each source failed, briefly; the fix is on its own line.
    assert report.count("pool.ntp.org rc 255: ssh host key changed\n") == 2, report


#: A pass interval and deadline that hold the longest repair budget the settings allow.
_ROOM_FOR_1800_S = Intervals(site_pass_s=3600, pass_deadline_s=2400)


@pytest.mark.parametrize(
    ("budget_s", "call_s", "intervals"),
    [(110, 7.0, None), (1800, 160.0, _ROOM_FOR_1800_S)],
    ids=["budget-110", "longest-budget-note"],
)
def test_eleven_sources_keep_every_exit_status_after_a_budget_stop(
    home_site: FakeSite,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    budget_s: int,
    call_s: float,
    intervals: Intervals | None,
) -> None:
    # The longest budget, 1800 s, makes the longest budget note: the field's tightest case.
    rig = _rig(home_site, _settings(tmp_path, budget_s=budget_s, intervals=intervals))
    # Fifteen characters each, as long as an IPv4 address can be; the calls fit eleven times,
    # each further one only while it and the 30 s verify read still fit.
    sources = tuple(f"t{n:02d}.example.net" for n in range(1, 13))
    setter = StderrClockSetter(
        source_list=sources,
        returncodes=dict.fromkeys(sources, 255),
        call_budget_s=call_s,
        tick=lambda: rig.monotonic.advance(call_s),
    )
    with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
        outcome = rig.run(setter)
    tried = [source for _, source in setter.calls]
    assert tried == list(sources[:11])
    message = with_clock_reports(None, outcome.clock_reports, site="home", tz=None)
    assert message is not None
    [tried_line] = [line for line in message.body.split("\n") if line.strip().startswith("Tried:")]
    assert f"the repair budget of {budget_s} s ran out" in tried_line
    for source in tried:
        assert f"{source} rc 255" in tried_line, (source, tried_line)
    # No source saw a changed host key, so there is nothing to fix by hand.
    assert not [line for line in message.body.split("\n") if "Fix:" in line]
    # The log line is not bound by the report's field: it keeps everything every source said.
    [logged] = [r for r in caplog.records if r.name == REPAIR_LOGGER]
    for source in tried:
        assert f"{source} rc 255: {source} said: " + "x" * 1000 in logged.__dict__["clock_repair_detail"]


_TIMED_OUT_DETAIL = "ssh: connect to host 192.0.2.11 port 22: Connection timed out"


@dataclass
class MixedFailureSetter(HostKeyChangedSetter):
    """A host-key setter whose sources named in ``timeouts`` time out instead (rc 124).

    Attributes:
        timeouts: The sources whose ssh runs out of time rather than meeting a changed host key.
    """

    timeouts: frozenset[str] = field(default_factory=frozenset[str])

    def set_from(self, ip: str, source: str) -> ClockSetAttempt:
        """Answer a timeout for a source in ``timeouts``, else as the host-key setter does."""
        attempt = super().set_from(ip, source)
        if source in self.timeouts:
            return ClockSetAttempt(source=source, returncode=124, detail=_TIMED_OUT_DETAIL, end=RunEnd.TIMED_OUT)
        return attempt


@pytest.mark.parametrize("budget_stop", [False, True], ids=["all-tried", "budget-stop"])
@pytest.mark.parametrize("alternating", [False, True], ids=["host-key", "alternating"])
def test_a_changed_host_key_s_fix_is_whole_in_the_report_at_eleven_long_sources(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, *, budget_stop: bool, alternating: bool
) -> None:
    # Eleven sources of fifteen characters fill the Tried: field with their rc entries alone (299
    # characters after a budget note), so the fix can only come through whole on a line of its own.
    rig = _rig(home_site, _settings(tmp_path, budget_s=110 if budget_stop else 150))
    state_dir = tmp_path / "state"
    sources = tuple(f"t{n:02d}.example.net" for n in range(1, 13 if budget_stop else 12))
    timeouts = frozenset(sources[1::2] if alternating else ())
    ssh = RecordingCommands(answers={"ssh": CommandResult(returncode=255, stderr=KEY_CHANGED)})
    setter = MixedFailureSetter(
        source_list=sources,
        returncodes=dict.fromkeys(sources, 255),
        call_budget_s=7.0,
        tick=(lambda: rig.monotonic.advance(7.0)) if budget_stop else None,
        real=SshClockSetter(
            ClockRepairSettings(), speaker_shell=SpeakerShell(SshSettings(), state_dir=state_dir, run=ssh)
        ),
        timeouts=timeouts,
    )
    with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
        outcome = rig.run(setter)
    message = with_clock_reports(None, outcome.clock_reports, site="home", tz=None)
    assert message is not None
    lines = message.body.split("\n")
    tried_ips = list(dict.fromkeys(ip for ip, _ in setter.calls))
    # A budget stop ends the step with the first speaker; otherwise both reset speakers are tried.
    assert tried_ips == (["192.0.2.11"] if budget_stop else ["192.0.2.11", "192.0.2.12"])
    fixes = {ip: _fix_sentence(ip, state_dir) for ip in tried_ips}
    tried_at = [index for index, line in enumerate(lines) if line.startswith("    Tried: ")]
    assert len(tried_at) == len(tried_ips)
    # Each report's Fix: line follows its Tried: line and carries the whole sentence.
    assert sorted(lines[index + 1] for index in tried_at) == sorted(f"    Fix: {fix}" for fix in fixes.values())
    for index in tried_at:
        assert ("the repair budget of 110 s ran out" in lines[index]) is budget_stop
        for source in sources[:11]:
            returncode = 124 if source in timeouts else 255
            assert f"{source} rc {returncode}" in lines[index], (source, lines[index])
    # The log line keeps the fix too, with everything every source said.
    logged = [r.__dict__ for r in caplog.records if r.name == REPAIR_LOGGER]
    assert sorted(entry["clock_repair_fix"] for entry in logged) == sorted(fixes.values())
    for entry in logged:
        assert entry["clock_repair_detail"].count(": ssh host key changed") == (6 if alternating else 1)
        assert (_TIMED_OUT_DETAIL in entry["clock_repair_detail"]) is alternating


def _fix_sentence(ip: str, state_dir: Path) -> str:
    forget = f"ssh-keygen -R {ip} -f {state_dir / 'known_hosts'}"
    return f"the speaker's ssh host key changed; if it was reset, run: {forget}"


# --- a host clock that was ahead or is behind: a record is dated after the host's time ------------

#: How far this host's clock ran ahead before it was corrected: longer than several windows.
SKEW_S = 10 * WINDOW_S


def _store_records(rig: Rig, records: dict[str, ClockRepairRecord]) -> None:
    store = rig.store()
    with store.lock():
        store.save(replace(store.load(), clock_repairs=records))


def _dated_ahead(result: ClockRepairResult, *, reported: bool) -> ClockRepairRecord:
    at = NOW + SKEW_S
    return ClockRepairRecord(
        at=at,
        result=result,
        clock_before=RESET,
        source=None,
        clock_after=None,
        detail="a.example rc 255",
        reported=reported,
        not_connected_reported_at=at if result is R.NOT_CONNECTED else None,
    )


def test_a_repair_dated_ahead_holds_the_speaker_one_window_from_the_correction(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    _store_records(rig, {ONE: _dated_ahead(R.DID_NOT_HOLD, reported=True)})
    tried: list[int] = []
    # The hold must not restart on every pass: the first pass that saw it ahead is kept in the state.
    for later in (0, STEP_S, WINDOW_S - 1, WINDOW_S):
        rig.reset_every_clock()
        setter = rig.setter()
        rig.run(setter, at=NOW + later)
        if "192.0.2.11" in [ip for ip, _source in setter.calls]:
            tried.append(later)
        else:
            assert rig.records()[ONE].at == NOW + SKEW_S
            assert rig.records()[ONE].ahead == AheadNote(since=NOW, seen_at=NOW + later)
    assert tried == [WINDOW_S]


def test_a_not_connected_report_dated_ahead_keeps_the_speaker_quiet_one_window_from_the_correction(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    _store_records(rig, {ONE: _dated_ahead(R.NOT_CONNECTED, reported=True)})
    owed = [_owed(rig.run(_never_gets_in(rig), at=NOW + later)) for later in (0, STEP_S, WINDOW_S - 1, WINDOW_S)]
    # Never two reports inside one window, and none held back for the length of the skew.
    assert owed == [[], [], [], [(ONE, NOW + WINDOW_S)]]


@pytest.mark.parametrize(
    ("stored", "shown"),
    [(R.NOT_CONNECTED, R.NOT_CONNECTED), (R.DID_NOT_HOLD, R.DID_NOT_HOLD), (R.IN_PROGRESS, R.INTERRUPTED)],
)
def test_an_unreported_repair_dated_ahead_is_reported_once_and_settled_by_its_delivery(
    home_site: FakeSite, tmp_path: Path, stored: ClockRepairResult, shown: ClockRepairResult
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    _store_records(rig, {ONE: _dated_ahead(stored, reported=False)})
    outcome = rig.run(_never_gets_in(rig))
    assert _owed(outcome) == [(ONE, NOW + SKEW_S)]
    rig.reports_delivered(outcome)
    settled = rig.records()[ONE]
    assert (settled.at, settled.result, settled.reported) == (NOW + SKEW_S, shown, True)


def test_a_departed_speaker_s_record_dated_ahead_goes_a_window_after_the_correction(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    _store_records(rig, {GONE: _dated_ahead(R.HELD, reported=True)})
    kept: list[bool] = []
    for later in (0, WINDOW_S - 1, WINDOW_S):
        rig.run(rig.setter(), at=NOW + later)
        kept.append(GONE in rig.records())
    assert kept == [True, True, False]


def test_the_report_of_a_repair_dated_ahead_names_the_real_offset_and_the_end_of_the_hold(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The host's clock was two days ahead when it was compared with the speaker's.
    rig = _rig(home_site, _settings(tmp_path))
    at = NOW + 2 * 86_400
    _store_records(rig, {ONE: replace(_dated_ahead(R.DID_NOT_HOLD, reported=False), at=at, clock_before=NOW)})
    outcome = rig.run(rig.setter())
    message = with_clock_reports(None, [r for r in outcome.clock_reports if r.device_id == ONE], site="home", tz=UTC)
    assert message is not None
    assert ", 2 d behind the watchdog's time" in message.body
    ends = datetime.fromtimestamp(NOW + WINDOW_S + 59, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
    assert f"Next attempt: not before {ends}" in message.body


def _clocks_before(rig: Rig, offset: int, healthy: Container[int]) -> None:
    rig.reset_every_clock()
    if offset in healthy:
        for speaker in rig.site.speakers.values():
            speaker.clock_time = _clock_body(NOW + offset)


# Every pass of these two opens the store anew, as a restarted service does.
def _reports_at(rig: Rig, offsets: Iterable[int], *, healthy: Container[int] = ()) -> list[int]:
    """The offsets from ``NOW`` whose pass owed a not-connected report; each is delivered at once."""
    reported: list[int] = []
    for offset in offsets:
        _clocks_before(rig, offset, healthy)
        outcome = rig.run(_never_gets_in(rig), at=NOW + offset)
        reported.extend(offset for _ in _owed(outcome))
        rig.reports_delivered(outcome)
    return reported


def _repairs_at(rig: Rig, offsets: Iterable[int], *, healthy: Container[int] = ()) -> list[int]:
    """The offsets from ``NOW`` whose pass set the clock, reset again before every pass not in ``healthy``."""
    repaired: list[int] = []
    for offset in offsets:
        _clocks_before(rig, offset, healthy)
        setter = rig.setter()
        outcome = rig.run(setter, at=NOW + offset)
        repaired.extend(offset for ip, _source in setter.calls if ip == "192.0.2.11")
        rig.reports_delivered(outcome)
    return repaired


_BEHIND = -5 * WINDOW_S
_AHEAD = SKEW_S
#: What the host's clock reads on each pass, and on which of them a speaker's turn comes.
_CLOCKS = {
    "behind for one pass": ((0, _BEHIND, 600, WINDOW_S - 1, WINDOW_S), [0, WINDOW_S]),
    "behind for some passes": ((0, _BEHIND, _BEHIND + WINDOW_S - 1, WINDOW_S - 1, WINDOW_S), [0, WINDOW_S]),
    "behind for longer than the window": (
        (0, _BEHIND, _BEHIND + 600, _BEHIND + WINDOW_S, _BEHIND + WINDOW_S + 600, _BEHIND + 2 * WINDOW_S),
        [0, _BEHIND + WINDOW_S, _BEHIND + 2 * WINDOW_S],
    ),
    # The limit of a wall clock, in this case and the next two: after a jump forward the last turn
    # looks older than it is, by at most the size of the jump.
    "behind past the record's own time, then corrected": (
        (0, -1800, -600, 600, WINDOW_S - 601, WINDOW_S - 600),
        [0, WINDOW_S - 600],
    ),
    "jumping ahead": ((0, _AHEAD, _AHEAD + WINDOW_S - 1), [0, _AHEAD]),
    "behind for longer than the window, then corrected": (
        (0, _BEHIND, _BEHIND + WINDOW_S, WINDOW_S + 600, 2 * WINDOW_S + 599, 2 * WINDOW_S + 600),
        [0, _BEHIND + WINDOW_S, WINDOW_S + 600, 2 * WINDOW_S + 600],
    ),
    "falling back further": ((0, -600, _BEHIND, _BEHIND + WINDOW_S - 1, _BEHIND + WINDOW_S), [0, _BEHIND + WINDOW_S]),
    "ahead, then corrected": ((_AHEAD, 0, 600, WINDOW_S - 1, WINDOW_S, WINDOW_S + 600), [_AHEAD, WINDOW_S]),
    "ahead, corrected, ahead again": (
        (_AHEAD, 0, _AHEAD + 600, _AHEAD + WINDOW_S - 1, _AHEAD + WINDOW_S),
        [_AHEAD, _AHEAD + WINDOW_S],
    ),
    "ahead, corrected, ahead, corrected": (
        (_AHEAD, 0, _AHEAD + 600, 1200, 1200 + WINDOW_S - 1, 1200 + WINDOW_S),
        [_AHEAD, 1200 + WINDOW_S],
    ),
    # The clock crosses the record's own time after a gap: the hold ends at most that gap late.
    "ahead, corrected, passes missed": ((1800, 0, 600, 2400, 5399, 5400), [1800, 5400]),
    "small steps around the record": ((0, -1, 0, 1, -1, -2, WINDOW_S - 3, WINDOW_S - 1, WINDOW_S), [0, WINDOW_S]),
}


@pytest.mark.parametrize("turns_at", [_reports_at, _repairs_at], ids=["reports", "repairs"])
@pytest.mark.parametrize(("offsets", "turns"), list(_CLOCKS.values()), ids=list(_CLOCKS))
def test_a_wrong_host_clock_gives_a_speaker_one_turn_per_window(
    home_site: FakeSite,
    tmp_path: Path,
    turns_at: Callable[[Rig, Iterable[int]], list[int]],
    offsets: tuple[int, ...],
    turns: list[int],
) -> None:
    assert turns_at(_rig(home_site, _settings(tmp_path)), offsets) == turns


@pytest.mark.parametrize("turns_at", [_reports_at, _repairs_at], ids=["reports", "repairs"])
@pytest.mark.parametrize(
    ("skew_s", "due"),
    [(1800, WINDOW_S + STEP_S), (3000, WINDOW_S + STEP_S), (36_000, WINDOW_S)],
    ids=["30 min ahead", "50 min ahead", "10 h ahead"],
)
def test_after_a_clock_that_ran_ahead_the_next_turn_comes_a_window_after_the_correction(
    home_site: FakeSite,
    tmp_path: Path,
    turns_at: Callable[[Rig, Iterable[int]], list[int]],
    skew_s: int,
    due: int,
) -> None:
    # A clock that walks to the record's own time inside the hold ends it one pass gap late, no more.
    passes = sorted({*range(0, due, STEP_S), WINDOW_S - 1, due - 1, due})
    assert turns_at(_rig(home_site, _settings(tmp_path)), (skew_s, *passes)) == [skew_s, due]


@pytest.mark.parametrize("turns_at", [_reports_at, _repairs_at], ids=["reports", "repairs"])
def test_a_clock_that_reaches_the_record_s_own_time_starts_no_second_hold(
    home_site: FakeSite, tmp_path: Path, turns_at: Callable[..., list[int]]
) -> None:
    own = 10 * WINDOW_S
    healthy = range(0, own, STEP_S)
    rig = _rig(home_site, _settings(tmp_path))
    assert turns_at(rig, (own, *healthy, own), healthy=healthy) == [own, own]


def test_a_pass_killed_while_the_clock_was_behind_does_not_open_the_window_early(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    assert _repairs_at(rig, (0,), healthy=(0,)) == []
    held = replace(_dated_ahead(R.HELD, reported=True), at=NOW)
    _store_records(rig, {ONE: held})
    rig.reset_every_clock()
    killed = rig.setter()

    def kill(_ip: str, _source: str) -> None:
        raise SimulatedKill

    killed.on_set = kill
    # Its write-ahead save, for another speaker, stored that the clock was behind; it completed nothing.
    with pytest.raises(SimulatedKill):
        rig.run(killed, at=NOW + _BEHIND)
    assert _repairs_at(rig, (600, WINDOW_S - 1, WINDOW_S)) == [WINDOW_S]


@pytest.mark.parametrize("offsets", [entry[0] for entry in _CLOCKS.values()], ids=list(_CLOCKS))
def test_an_undelivered_report_stays_owed_under_its_own_time_whatever_the_host_clock_does(
    home_site: FakeSite, tmp_path: Path, offsets: tuple[int, ...]
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    owed = [_owed(rig.run(_never_gets_in(rig), at=NOW + offset)) for offset in offsets]
    assert owed == [[(ONE, NOW + offsets[0])]] * len(offsets)


# --- what the log says, a setter with no source, departed speakers -----------------------------------

GONE = "F0F0000000FF"


def _refusals(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [
        (r.__dict__["clock_repair_device"], r.__dict__["clock_repair_refused"])
        for r in caplog.records
        if r.name == REPAIR_LOGGER and "clock_repair_refused" in r.__dict__
    ]


def test_a_speaker_held_back_by_its_window_or_its_owed_report_says_so_in_the_log(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Not delivered: inside the window it is the window that holds the speakers, after it the report.
    rig = _rig(home_site, _settings(tmp_path))
    rig.run(rig.setter())
    rig.reset_every_clock()
    with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
        rig.run(rig.setter(), at=NOW + STEP_S)
        rig.run(rig.setter(), at=NOW + WINDOW_S)
    assert _refusals(caplog) == [
        (ONE, "in-window"),
        (TWO, "in-window"),
        (ONE, "report-owed"),
        (TWO, "report-owed"),
    ]


def test_a_clock_right_on_the_re_read_says_so_in_the_log(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    inner = home_site.transport()

    def handle(request: httpx2.Request) -> httpx2.Response:
        response = inner.handle_request(request)
        if request.url.path == "/clockTime":
            home_site.speakers[request.url.host].clock_time = _clock_body(NOW)
        return response

    with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
        rig.run(rig.setter(), transport=httpx2.MockTransport(handle))
    assert _refusals(caplog) == [(ONE, "state-moved"), (TWO, "state-moved")]


@pytest.mark.parametrize(
    ("enabled", "kinds"),
    [(False, (K.CLOCK_RESET,)), (True, OTHER_KIND)],
    ids=["repair disabled", "clock-reset not in kinds"],
)
def test_a_repair_switched_off_logs_no_refusal(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, enabled: bool, kinds: tuple[FindingKind, ...]
) -> None:
    hold = 1 if kinds == OTHER_KIND else 0
    rig = _rig(home_site, _settings(tmp_path, enabled=enabled, kinds=kinds, confirm_hold_s=hold))
    with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
        rig.run(rig.setter())
    assert [r for r in caplog.records if r.name == REPAIR_LOGGER] == []


def test_a_setter_with_no_source_leaves_no_record_and_the_pass_completes(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    setter = rig.setter(sources=())
    with caplog.at_level(logging.WARNING, logger=REPAIR_LOGGER):
        outcome = rig.run(setter)
    assert setter.calls == []
    assert rig.records() == {}
    assert _clock_alerts(outcome) == {ONE, TWO}
    warned = [
        (r.__dict__["clock_repair_device"], r.__dict__["clock_repair_stopped_before"])
        for r in caplog.records
        if r.name == REPAIR_LOGGER
    ]
    assert warned == [(ONE, "a time source"), (TWO, "a time source")]


def test_a_departed_speaker_s_reported_record_goes_once_its_window_ended(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, _settings(tmp_path))
    old = ClockRepairRecord(
        at=NOW - WINDOW_S,
        result=R.HELD,
        clock_before=RESET,
        source="pool.ntp.org",
        clock_after=NOW - WINDOW_S,
        detail="pool.ntp.org rc 0",
        reported=True,
    )
    store = rig.store()
    with store.lock():
        store.save(replace(store.load(), clock_repairs={GONE: old, ONE: old}))
    # No clock is reset, so the step itself has nothing to do: the records go all the same.
    for speaker in rig.site.speakers.values():
        speaker.clock_time = _clock_body(NOW)
    rig.run(rig.setter())
    assert rig.records() == {ONE: old}
