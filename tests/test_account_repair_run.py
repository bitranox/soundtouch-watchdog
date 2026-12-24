"""One account repair against the in-process service: reserve, re-read, write ahead, adopt, settle.

The repair ends its own pass ``not-verified`` with every speaker of the account pending; the next
regular pass judges them. A plan the budget cannot carry is refused ``no-time`` before any request
or record; a precondition refusal sends nothing (G1, G16), a speaker of the account not READY at
the re-read included; a dry run, or a run without a writer,
sends nothing (G13a, G14a); an adopt the service ignores is judged as not held by the next read
(G4b). An attempt whose every adopt provably wrote nothing (never sent, refused, unauthorized)
keeps nothing: the account's record is put back as it was before the attempt, no window starts,
the refusal goes to the log line, and the next pass may plan the account again. An adopt whose
answer says nothing may have written and is judged by the next regular pass. The record's start is
read after the re-read, the time its minimum age is measured from. An attempt hands back its re-read
only when every speaker of the account was read well enough to judge: answered as itself with its
copy, radio source READY, not wedged. A plan refused before its write-ahead does
not use up the pass's one repair, and a chooser that offers a refused account again ends the step.
"""

from __future__ import annotations

import itertools
import logging
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.aftertouch.client import ServiceCallLimits
from soundtouch_watchdog.adapters.aftertouch.repair_writer import HttpRepairWriter
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    NOW,
    PEER,
    SERVICE,
    SIX,
    TARGET,
    account_plan,
    account_site,
    orion_preset,
    orion_rows,
    presets_body,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock, ManualMonotonic, RequestClock, TickingClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.application.account_repair import (
    AccountRepairPorts,
    AccountRepairRun,
    repair_first_account,
    run_repair,
)
from soundtouch_watchdog.application.repair_budget import RepairBudget
from soundtouch_watchdog.application.site import read_address
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairPolicy,
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    judge_repair,
)
from soundtouch_watchdog.domain.account_report import STANDING_REFUSALS
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.readings import DeviceRef
from soundtouch_watchdog.domain.repair_types import RefusalReason, RepairResult

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator

    from soundtouch_watchdog.application.ports import Clock
    from soundtouch_watchdog.application.site import SiteAccess
    from soundtouch_watchdog.domain.repair import RepairPlan

WHOLE = stored_body(orion_rows())
ADOPT = f"{SERVICE}/api/control/devices/{TARGET.ip}/stored-presets/adopt"
#: One wave of re-reads (30 s speaker + 30 s service), one adopt (30 s) and the settle (5 s).
ONE_SLOT_S = 95
#: The last verify_after_s: the age at which the next regular pass judges the repair.
MIN_AGE_S = 70
#: The whole repair budget of a pass, comfortably above any plan here: a plan refused for want of
#: time then only ran short of what the clock and wedge steps left.
WHOLE_S = 600.0


def _advice(needed_s: float) -> str:
    # The settings' own wording is the load check's (tested there); here only that it is used.
    return f"raise it to {needed_s:g}"


class _Rig:
    """One account site, the repairs as saved, and the settles waited."""

    def __init__(self, site: FakeSite, access: SiteAccess) -> None:
        self.site = site
        self.access = access
        self.saved: list[tuple[AccountRepairs, int]] = []
        self.waited: list[float] = []
        self.monotonic: Callable[[], float] = ManualMonotonic(1000.0)
        self.clock: Clock = FixedClock(NOW)
        #: Where the writer sends its adopts; an address nothing answers at makes every adopt not-sent.
        self.writer_base = SERVICE

    def run(
        self, *, live: bool = True, writer: bool = True, budget_s: float = 150.0, whole_budget_s: float = WHOLE_S
    ) -> AccountRepairRun:
        limits = ServiceCallLimits(budget_s=30.0, max_body_bytes=65_536)
        ports = None
        if writer:
            http = HttpRepairWriter(self.writer_base, timeout_s=5.0, limits=limits, transport=self.site.transport())
            ports = AccountRepairPorts(writer=http, wait=self.waited.append, monotonic=self.monotonic)
        return AccountRepairRun(
            policy=AccountRepairPolicy(enabled=True, dry_run=not live, window_s=21_600, plan=None, ending_chars=4),
            ending_width=4,
            budget_s=budget_s,
            whole_budget_s=whole_budget_s,
            budget_advice=_advice,
            read_budget_s=30.0,
            service_budget_s=30.0,
            max_parallel=4,
            settle_s=5,
            quiet_s=180,
            site=self.access,
            clock=self.clock,
            ports=ports,
            save=lambda repairs: self.saved.append((repairs, len(self.adopts()))),
        )

    def adopts(self) -> list[str]:
        return [request for request in self.site.requests if request.startswith("POST ")]


@pytest.fixture
def rig() -> Iterator[_Rig]:
    site = account_site()
    with site_opener(transport=site.transport(), clock=FixedClock(NOW))(
        WatchdogSettings(service_url=SERVICE)
    ) as access:
        yield _Rig(site, access)


def test_a_live_repair_writes_ahead_adopts_settles_and_leaves_every_speaker_pending(rig: _Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    result = run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    assert result.outcome.result is RepairResult.NOT_VERIFIED
    assert rig.adopts() == [f"POST {ADOPT}"]
    assert rig.waited == [5]
    assert [(saved.records[ACCOUNT].result, adopted) for saved, adopted in rig.saved] == [(RepairResult.IN_PROGRESS, 0)]
    record = result.repairs.records[ACCOUNT]
    assert record.result is RepairResult.NOT_VERIFIED
    assert record.pending_verify == tuple(sorted((TARGET.device_id, PEER.device_id)))
    assert dict(record.before) == {TARGET.device_id: SIX, PEER.device_id: SIX}
    assert result.outcome.detail == f"adopted button 3 into account ...{ACCOUNT[-4:]}'s copy"
    assert result.reread == result.outcome.before


def test_the_outcome_names_each_pending_speaker_once(rig: _Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    plan = replace(account_plan(), account_devices=(TARGET, PEER, PEER))
    result = run_repair(plan, rig.run(), AccountRepairs.empty())
    assert result.outcome.unverified == tuple(sorted((TARGET.device_id, PEER.device_id)))


def test_a_plan_the_budget_cannot_carry_is_refused_before_any_request_or_record(rig: _Rig) -> None:
    # The whole budget carries the plan; what is left of it this pass does not: a later pass,
    # whose clock and wedge steps take less, may, so the refusal is no standing one.
    result = run_repair(account_plan(3, 5), rig.run(budget_s=ONE_SLOT_S + 29), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.NO_TIME
    assert result.outcome.refusal.reason not in STANDING_REFUSALS
    assert result.outcome.refusal.detail == f"needs {ONE_SLOT_S + 30} s, {ONE_SLOT_S + 29} s left"
    assert (rig.site.requests, rig.saved) == ([], [])
    assert result.repairs == AccountRepairs.empty()
    assert (result.reread, dict(result.outcome.before)) == (None, {})


@pytest.mark.parametrize("live", [True, False], ids=["live", "dry-run"])
def test_a_plan_the_whole_budget_can_never_carry_is_a_standing_refusal(rig: _Rig, *, live: bool) -> None:
    # Two buttons need 125 s; a whole budget of 124 s never carries them, whatever the clock step
    # leaves, so the alert must say repair cannot run and what to raise.
    whole = ONE_SLOT_S + 29
    result = run_repair(
        account_plan(3, 5), rig.run(live=live, budget_s=whole, whole_budget_s=whole), AccountRepairs.empty()
    )
    refusal = result.outcome.refusal
    assert refusal is not None
    assert refusal.reason is RefusalReason.BUDGET_TOO_SMALL
    assert refusal.reason in STANDING_REFUSALS
    reserves = "" if live else " (what the live repair reserves)"
    assert refusal.detail == (
        f"needs {ONE_SLOT_S + 30} s{reserves}, more than the whole repair budget ({whole} s): "
        f"repair cannot run on this account; raise it to {ONE_SLOT_S + 30}"
    )
    assert (rig.site.requests, rig.saved) == ([], [])
    assert result.repairs == AccountRepairs.empty()


def test_a_budget_that_carries_the_plan_exactly_performs_it(rig: _Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    result = run_repair(account_plan(), rig.run(budget_s=ONE_SLOT_S), AccountRepairs.empty())
    assert result.outcome.result is RepairResult.NOT_VERIFIED


def test_a_dry_run_re_reads_and_sends_nothing(rig: _Rig) -> None:
    result = run_repair(account_plan(), rig.run(live=False, budget_s=ONE_SLOT_S), AccountRepairs.empty())
    assert result.outcome.result is RepairResult.DRY_RUN
    assert (rig.adopts(), rig.saved, rig.waited) == ([], [], [])
    assert result.repairs.records[ACCOUNT].result is RepairResult.DRY_RUN
    assert result.outcome.detail == (
        f"would adopt button 3 into account ...{ACCOUNT[-4:]}'s copy (the live repair's {ONE_SLOT_S} s fit the budget)"
    )


@pytest.mark.parametrize("writer", [True, False], ids=["dry-policy", "no-writer"])
def test_a_dry_run_is_refused_for_want_of_time_where_the_live_repair_would_be(rig: _Rig, *, writer: bool) -> None:
    # A dry run that reserved only its re-read (60 s) would report "would adopt" on a budget the
    # live repair is refused on every pass: it reserves what the live one would instead.
    short = ONE_SLOT_S - 1
    live = run_repair(account_plan(), rig.run(budget_s=short), AccountRepairs.empty())
    # Without a writer the run has no ports, so its budget would run on the machine's clock and what
    # is left would depend on the host's speed: the budget is handed in, on the rig's clock.
    budget = RepairBudget.after(short, monotonic=rig.monotonic)
    dry_run = rig.run(live=False, writer=writer, budget_s=short)
    dry = run_repair(account_plan(), dry_run, AccountRepairs.empty(), budget=budget)
    for result in (live, dry):
        assert result.outcome.refusal is not None
        assert result.outcome.refusal.reason is RefusalReason.NO_TIME
    assert dry.outcome.refusal is not None
    assert dry.outcome.refusal.detail == f"needs {ONE_SLOT_S} s (what the live repair reserves), {short} s left"
    assert (rig.site.requests, rig.saved) == ([], [])


def test_a_run_without_ports_is_held_to_its_own_budget(rig: _Rig) -> None:
    # Its budget runs on the machine's clock, which never leaves more than ``budget_s``: refused
    # on any host. What is left is not compared, since that is a reading of the running clock.
    run = rig.run(live=False, writer=False, budget_s=ONE_SLOT_S - 1)
    result = run_repair(account_plan(), run, AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.NO_TIME
    assert rig.site.requests == []


def test_a_live_policy_without_a_writer_runs_dry(rig: _Rig) -> None:
    result = run_repair(account_plan(), rig.run(writer=False), AccountRepairs.empty())
    assert result.outcome.result is RepairResult.DRY_RUN
    assert rig.adopts() == []


def test_a_detail_names_the_account_by_its_ending_only(rig: _Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    detail = run_repair(account_plan(), rig.run(), AccountRepairs.empty()).outcome.detail
    assert ACCOUNT not in detail
    assert f"account ...{ACCOUNT[-4:]}'s copy" in detail


def _serve_presets(site: FakeSite, ip: str, slot: int, stream: str) -> None:
    presets = tuple(orion_preset(slot, stream) if p.slot == slot else p for p in SIX)
    site.speakers[ip].presets = presets_body(presets)


def test_a_target_changed_since_planning_is_refused_and_its_re_read_handed_back(rig: _Rig) -> None:
    other = "https://other.example.com/live"
    _serve_presets(rig.site, TARGET.ip, 3, other)
    _serve_presets(rig.site, PEER.ip, 3, other)
    result = run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.PLAN_STALE
    assert (rig.adopts(), rig.saved) == ([], [])
    assert dict(result.outcome.before) == {}
    assert result.reread is not None
    assert result.reread[TARGET.device_id].presets[2].stream == other


def test_never_touches_a_speaker_that_did_not_answer(rig: _Rig) -> None:
    rig.site.speakers[TARGET.ip].reachable = False
    result = run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.NOT_ANSWERING
    assert (rig.adopts(), rig.saved) == ([], [])
    assert (result.reread, dict(result.outcome.before)) == (None, {})


def test_a_re_read_missing_a_speaker_is_not_handed_back(rig: _Rig) -> None:
    # The peer did not answer: a view taken from this re-read would drop it from the account.
    rig.site.speakers[PEER.ip].reachable = False
    result = run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.ACCOUNT_NOT_READ
    assert (result.reread, dict(result.outcome.before)) == (None, {})


def _radio_not_ready(rig: _Rig, ip: str) -> None:
    speaker = rig.site.speakers[ip]
    speaker.sources = speaker.sources.replace(b'status="READY"', b'status="UNAVAILABLE"')


@pytest.mark.parametrize("live", [False, True], ids=["dry-run", "live"])
def test_a_peer_not_ready_at_the_re_read_is_refused_naming_it_and_nothing_is_written(rig: _Rig, *, live: bool) -> None:
    # The adopt reaches every speaker of the account, and planning trusts no presets read while
    # the radio source is not READY: the peer's would decide the write and the later verdict.
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    _radio_not_ready(rig, PEER.ip)
    result = run_repair(account_plan(), rig.run(live=live), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.RADIO_NOT_READY
    assert PEER.name in result.outcome.refusal.detail
    assert (rig.adopts(), rig.saved, rig.waited) == ([], [], [])
    assert result.repairs == AccountRepairs.empty()
    assert result.reread is None


def test_a_re_read_of_a_wedged_target_is_not_handed_back(rig: _Rig) -> None:
    rig.site.speakers[TARGET.ip].now_playing = (
        f'<?xml version="1.0" encoding="UTF-8" ?><nowPlaying deviceID="{TARGET.device_id}" source="SETUP">'
        '<ContentItem source="SETUP" isPresetable="false" /></nowPlaying>'
    ).encode()
    result = run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.WEDGED
    assert (result.reread, dict(result.outcome.before)) == (None, {})


def _next_pass(rig: _Rig, repairs: AccountRepairs) -> RepairResult:
    readings = {d.device_id: read_address(rig.access, (d,), service_up=True)[0] for d in (TARGET, PEER)}
    return judge_repair(repairs.records[ACCOUNT], readings, now=NOW + MIN_AGE_S, min_age_s=MIN_AGE_S).result


FINDING = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3 missing in the service's copy")
#: The account's repair before this attempt: one that held, its window long over.
EARLIER = AccountRepairs(
    records={
        ACCOUNT: AccountRepairRecord(
            at=NOW - 7 * 3600,
            result=RepairResult.HELD,
            target=TARGET.device_id,
            writes=(),
            before={},
            after={},
            pending_verify=(),
            detail="every speaker of the account holds the written buttons",
            reported=True,
        )
    },
    views={},
)
#: Where nothing answers: an adopt sent there never makes a connection.
NOWHERE = "http://192.0.2.99:8000"
NOTHING_WRITTEN = f"nothing written to account ...{ACCOUNT[-4:]}'s copy"


def _no_write(rig: _Rig, failure: str) -> str:
    # Scripts the adopt so it provably writes nothing, and returns the line its refusal reads.
    path = f"/api/control/devices/{TARGET.ip}/stored-presets/adopt"
    if failure == "not-sent":
        rig.writer_base = NOWHERE
        return f"{NOTHING_WRITTEN}: not-sent at button 3: POST {path}: "
    status, why = {
        "refused-404": (404, f"refused at button 3: POST {path}: HTTP 404"),
        "refused-409": (409, "refused at button 3: the speaker holds nothing in slot 3 (HTTP 409)"),
        "unauthorized-401": (
            401,
            f"unauthorized at button 3: POST {path}: HTTP 401: the service's control area asks for credentials",
        ),
    }[failure]
    rig.site.adopt(TARGET.ip, status=status)
    return f"{NOTHING_WRITTEN}: {why}"


NO_WRITE = ["not-sent", "refused-404", "refused-409", "unauthorized-401"]


@pytest.mark.parametrize("failure", NO_WRITE)
@pytest.mark.parametrize("prior", [AccountRepairs.empty(), EARLIER], ids=["no-record-before", "a-record-before"])
def test_an_attempt_that_wrote_nothing_puts_the_account_s_record_back_and_keeps_nothing(
    rig: _Rig, failure: str, prior: AccountRepairs
) -> None:
    said = _no_write(rig, failure)
    result = run_repair(account_plan(3, 5), rig.run(budget_s=200), prior)
    assert len(rig.adopts()) == 1
    assert result.outcome.result is RepairResult.REFUSED
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.NOTHING_WRITTEN
    assert result.outcome.refusal.detail.startswith(said)
    # Written ahead before the adopt, put back after it: what stays on disk is the state before.
    assert [adopted for _, adopted in rig.saved] == [0, 1]
    assert rig.saved[0][0].records[ACCOUNT].result is RepairResult.IN_PROGRESS
    assert rig.saved[1][0] == prior
    assert result.repairs == prior
    assert prior.window_problem(FINDING, ACCOUNT, now=NOW, policy=rig.run().policy) is None
    assert rig.waited == []


def test_an_attempt_that_wrote_nothing_is_stamped_with_the_reading_after_its_re_read(rig: _Rig) -> None:
    # The write-ahead started at the reading taken after the re-read; the refusal that puts it back
    # carries that same reading, never a later one or none.
    _no_write(rig, "refused-409")
    clock = TickingClock(NOW)
    rig.clock = clock
    result = run_repair(account_plan(3, 5), rig.run(budget_s=200), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.NOTHING_WRITTEN
    assert clock.readings == [NOW]
    assert rig.saved[0][0].records[ACCOUNT].at == NOW
    assert result.outcome.at == NOW


def test_an_attempt_that_wrote_nothing_hands_back_its_re_read(rig: _Rig) -> None:
    # Nothing reached the copy, so the re-read still stands for the account's view: the step plans
    # the rest of the pass from it.
    _no_write(rig, "refused-409")
    result = run_repair(account_plan(3, 5), rig.run(budget_s=200), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.NOTHING_WRITTEN
    assert result.reread is not None
    assert {device_id: reading.device.device_id for device_id, reading in result.reread.items()} == {
        TARGET.device_id: TARGET.device_id,
        PEER.device_id: PEER.device_id,
    }


def test_an_attempt_that_wrote_nothing_logs_the_refusal_with_its_class(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    said = _no_write(rig, "refused-409")
    with caplog.at_level(logging.INFO, logger="soundtouch_watchdog.application.account_repair"):
        run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("account repair from")]
    assert lines == [f"account repair from {TARGET.name} ({TARGET.device_id}): refused, nothing-written: {said}"]


@pytest.mark.parametrize(
    ("failure", "level"),
    [("not-sent", "INFO"), ("refused-404", "WARNING"), ("refused-409", "WARNING"), ("unauthorized-401", "WARNING")],
)
def test_a_refusal_the_service_answered_is_logged_as_a_warning(
    rig: _Rig, caplog: pytest.LogCaptureFixture, failure: str, level: str
) -> None:
    # The service said no (a missing endpoint, a control area asking for credentials): that
    # repeats every pass until a person acts, so it is not left at the level of routine refusals.
    # A connection that did not happen is a passing outage and stays INFO.
    _no_write(rig, failure)
    with caplog.at_level(logging.INFO, logger="soundtouch_watchdog.application.account_repair"):
        run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    levels = [r.levelname for r in caplog.records if r.getMessage().startswith("account repair from")]
    assert levels == [level]


def test_a_kill_between_the_write_ahead_and_putting_the_record_back_leaves_it_interrupted(rig: _Rig) -> None:
    # The process dies while it saves the record back: the file still holds the write-ahead
    # record, which the next pass's load turns into an interrupted repair and a latch.
    _no_write(rig, "refused-409")
    disk: list[AccountRepairs] = []

    def save(repairs: AccountRepairs) -> None:
        if disk:
            raise SystemExit("killed")
        disk.append(repairs)

    with pytest.raises(SystemExit):
        run_repair(account_plan(), replace(rig.run(), save=save), AccountRepairs.empty())
    assert disk[-1].records[ACCOUNT].result is RepairResult.IN_PROGRESS
    reloaded = disk[-1].interrupted(now=NOW + 600, ending_chars=4)
    assert reloaded.latch is not None
    assert reloaded.latch.reason is LatchReason.INTERRUPTED


def test_a_pass_whose_repair_wrote_nothing_performs_no_other_repair(rig: _Rig) -> None:
    _no_write(rig, "refused-409")
    asked, choose = _chooser([account_plan(), replace(account_plan(), account=OTHER_ACCOUNT)])
    attempts = repair_first_account(choose, rig.run(), AccountRepairs.empty())
    assert [a.outcome.result for a in attempts] == [RepairResult.REFUSED]
    assert asked == [()]
    assert len(rig.adopts()) == 1


def test_an_adopt_whose_answer_says_nothing_keeps_its_record_and_its_window(rig: _Rig) -> None:
    # A 503 may come after the service stored the row: the attempt is recorded as written.
    rig.site.adopt(TARGET.ip, status=503)
    result = run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    assert result.outcome.result is RepairResult.NOT_VERIFIED
    assert [(saved.records[ACCOUNT].result, adopted) for saved, adopted in rig.saved] == [(RepairResult.IN_PROGRESS, 0)]
    record = result.repairs.records[ACCOUNT]
    assert (record.result, record.pending_verify) == (
        RepairResult.NOT_VERIFIED,
        tuple(sorted((TARGET.device_id, PEER.device_id))),
    )
    refusal = result.repairs.window_problem(FINDING, ACCOUNT, now=NOW + 2 * 3600, policy=rig.run().policy)
    assert refusal is not None
    assert refusal.reason is RefusalReason.IN_WINDOW
    assert rig.waited == [5]


def test_the_record_starts_when_the_re_read_has_answered(rig: _Rig) -> None:
    # The minimum age before judging, and the hour a pending speaker is waited for, run from the
    # record's start: taken before the re-read, it would place the write earlier than it was.
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    rig.clock = RequestClock(rig.site, NOW)
    result = run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    reread = rig.site.requests.index(f"POST {ADOPT}")
    assert reread > 0
    assert rig.saved[0][0].records[ACCOUNT].at == NOW + reread
    assert result.repairs.records[ACCOUNT].at == NOW + reread


def test_an_adopt_whose_answer_says_nothing_may_have_written_and_is_judged(rig: _Rig) -> None:
    # A 500 may come after the service stored the row: the write counts, the next pass judges it.
    rig.site.adopt(TARGET.ip, status=500)
    result = run_repair(account_plan(3, 5), rig.run(budget_s=200), AccountRepairs.empty())
    assert [write.slot for write in result.outcome.sent] == [3]
    assert result.outcome.detail == (
        f"adopted nothing into account ...{ACCOUNT[-4:]}'s copy; stopped at button 3: "
        f"POST {ADOPT.removeprefix(SERVICE)}: HTTP 500"
    )
    record = result.repairs.records[ACCOUNT]
    assert record.pending_verify == tuple(sorted((TARGET.device_id, PEER.device_id)))
    assert _next_pass(rig, result.repairs) is RepairResult.DID_NOT_HOLD


def test_an_adopt_the_service_does_not_keep_did_not_hold(rig: _Rig) -> None:
    rig.site.adopt(TARGET.ip)
    repairs = run_repair(account_plan(), rig.run(), AccountRepairs.empty()).repairs
    assert _next_pass(rig, repairs) is RepairResult.DID_NOT_HOLD


def test_an_adopt_the_service_keeps_held_on_the_next_read(rig: _Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    repairs = run_repair(account_plan(), rig.run(), AccountRepairs.empty()).repairs
    assert _next_pass(rig, repairs) is RepairResult.HELD


# --- one repair per pass ------------------------------------------------------------------------

OTHER_ACCOUNT = "2000002"


def _chooser(plans: list[RepairPlan]) -> tuple[list[tuple[str, ...]], Callable[[Collection[str]], RepairPlan | None]]:
    asked: list[tuple[str, ...]] = []

    def choose(excluded: Collection[str]) -> RepairPlan | None:
        asked.append(tuple(excluded))
        return next((plan for plan in plans if plan.account not in excluded), None)

    return asked, choose


def test_a_plan_refused_before_its_write_ahead_does_not_use_up_the_pass_s_repair(rig: _Rig) -> None:
    rig.site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    not_quiet = replace(account_plan(quiet_since=NOW - 10), account=OTHER_ACCOUNT)
    asked, choose = _chooser([not_quiet, account_plan(), replace(account_plan(), account="3000003")])
    attempts = repair_first_account(choose, rig.run(), AccountRepairs.empty())
    assert [a.outcome.result for a in attempts] == [RepairResult.REFUSED, RepairResult.NOT_VERIFIED]
    assert asked == [(), (OTHER_ACCOUNT,)]
    assert rig.adopts() == [f"POST {ADOPT}"]


def test_nothing_due_performs_nothing(rig: _Rig) -> None:
    _, choose = _chooser([])
    assert repair_first_account(choose, rig.run(), AccountRepairs.empty()) == ()
    assert rig.site.requests == []


def test_every_attempt_shares_one_budget(rig: _Rig) -> None:
    # 70 s pass during the first attempt: a fresh budget would carry the second plan, the shared
    # one has 85 s left of 155.
    ticks = itertools.chain([1000.0, 1000.0], itertools.repeat(1070.0))
    rig.monotonic = lambda: next(ticks)
    rig.site.speakers[TARGET.ip].reachable = False
    _, choose = _chooser([replace(account_plan(), account=OTHER_ACCOUNT), account_plan()])
    attempts = repair_first_account(choose, rig.run(budget_s=ONE_SLOT_S + 60), AccountRepairs.empty())
    reasons = [a.outcome.refusal.reason for a in attempts if a.outcome.refusal is not None]
    assert reasons == [RefusalReason.NOT_ANSWERING, RefusalReason.NO_TIME]


def test_a_chooser_that_offers_a_refused_account_again_ends_the_step(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    rig.site.speakers[TARGET.ip].reachable = False
    asked: list[tuple[str, ...]] = []

    def stubborn(excluded: Collection[str]) -> RepairPlan | None:
        # Offers the same account whatever it is told to leave out; stops after three asks only
        # so a step that never ends fails here instead of hanging.
        asked.append(tuple(excluded))
        return account_plan() if len(asked) <= 3 else None

    attempts = repair_first_account(stubborn, rig.run(budget_s=1000), AccountRepairs.empty())
    assert [a.outcome.result for a in attempts] == [RepairResult.REFUSED]
    assert asked == [(), (ACCOUNT,)]
    said = [(r.levelname, r.getMessage()) for r in caplog.records if "offered again" in r.getMessage()]
    assert said == [
        ("ERROR", f"account repair: account ...{ACCOUNT[-4:]} was offered again after it was refused; the step ends")
    ]


# --- the re-read reads each address once; a refusal is stamped once ---------------------------------


def _reads_of(site: FakeSite, ip: str) -> int:
    return site.requests.count(f"GET http://{ip}:8090/info")


def test_a_box_answering_for_two_speakers_is_re_read_once_and_reserved_as_one_wave(rig: _Rig) -> None:
    # Two speakers expected at the target's address: one read of the box serves both, as a pass
    # reads the site, and the reservation counts that one wave. One wave is all the budget holds
    # (one wave, one adopt and the settle; two waves would need 155 s).
    twin = DeviceRef(TARGET.ip, "F0F0000000FF", "Twin")
    plan = replace(account_plan(), account_devices=(TARGET, twin))
    run = replace(rig.run(live=False), max_parallel=1, budget_s=float(ONE_SLOT_S))
    result = run_repair(plan, run, AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.ACCOUNT_NOT_READ
    assert _reads_of(rig.site, TARGET.ip) == 1


def test_a_refused_attempt_reads_the_clock_once_and_is_stamped_with_that_reading(rig: _Rig) -> None:
    # The precondition judged at the reading taken after the re-read; the refusal carries it.
    clock = TickingClock(NOW)
    rig.clock = clock
    rig.site.speakers[PEER.ip].reachable = False
    result = run_repair(account_plan(), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.ACCOUNT_NOT_READ
    assert clock.readings == [NOW]
    assert result.outcome.at == NOW


def test_a_plan_refused_for_want_of_time_is_logged_as_a_warning(rig: _Rig, caplog: pytest.LogCaptureFixture) -> None:
    # The budget refuses it on every pass it is due: a routine-level line would hide that.
    with caplog.at_level(logging.INFO, logger="soundtouch_watchdog.application.account_repair"):
        run_repair(account_plan(3, 5), rig.run(budget_s=ONE_SLOT_S + 29), AccountRepairs.empty())
    [record] = [r for r in caplog.records if "no-time" in r.getMessage()]
    assert record.levelno == logging.WARNING
