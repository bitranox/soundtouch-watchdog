"""What ``on_error`` holds back and what it sends, part by part."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date
from typing import TYPE_CHECKING, Any

import pytest
from wifi_samples import at, check_failed, filled, lost, off_wifi, reading, report_of, silent

from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, latch_words
from soundtouch_watchdog.domain.account_report import AccountReport
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.clock_report import ClockReport
from soundtouch_watchdog.domain.message_part import MessageLevel, MessagePart
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.routing import (
    NotifierSwitches,
    RepairReports,
    Routed,
    route_start,
    with_routed_repairs,
    with_routed_wifi_report,
)
from soundtouch_watchdog.domain.self_report import CorruptReport, Start
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult
from soundtouch_watchdog.domain.wedge_report import WedgeReport
from soundtouch_watchdog.domain.wifi_report import LeftSet
from soundtouch_watchdog.domain.wifi_report_message import ReportNotMade

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from soundtouch_watchdog.domain.wifi_report import Reading

pytestmark = pytest.mark.os_agnostic

#: Every message at on_error, built the way the settings build it.
QUIET = NotifierSwitches.at_levels(
    dict.fromkeys(MessagePart, MessageLevel.ON_ERROR), muted_kinds=frozenset(), repair_on=True, wifi_on=True
)
LOUD = NotifierSwitches()
OFF = NotifierSwitches(parts=frozenset())
OUTAGE_S = 3600
NOW = 1_790_519_120
CORRUPT = CorruptReport(moved_to="/s/state.json.corrupt", found_at=NOW - 5)
#: A start ten minutes after the last pass: an update, or a restart by hand.
RESTARTED = Start(started_at=NOW, last_pass_at=NOW - 600, state_read=True, corrupt=None)


# --- the start message ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changed", "sent"),
    [
        pytest.param({}, False, id="a-short-stop"),
        pytest.param({"last_pass_at": NOW - OUTAGE_S}, False, id="at-the-limit"),
        pytest.param({"last_pass_at": NOW - OUTAGE_S - 1}, True, id="past-the-limit"),
        pytest.param({"last_pass_at": None}, False, id="the-first-start-of-all"),
        pytest.param({"last_pass_at": NOW + 1}, True, id="a-clock-behind-the-last-pass"),
        pytest.param({"last_pass_at": None, "state_read": False}, True, id="state-not-readable"),
        pytest.param({"corrupt": CORRUPT}, True, id="state-damaged"),
        pytest.param({"db_corrupt": CORRUPT}, True, id="samples-damaged"),
    ],
)
def test_a_start_is_sent_on_error_only_after_an_outage_or_with_lost_data(changed: dict[str, Any], sent: bool) -> None:
    start = replace(RESTARTED, **changed)
    messages = {
        name: route_start(switches, start=start, outage_s=OUTAGE_S, site="home", tz=UTC).message
        for name, switches in (("quiet", QUIET), ("loud", LOUD))
    }
    assert messages["loud"] is not None
    # The whole start message, not only the notice of the damaged file that goes out without one.
    assert messages["quiet"] == (messages["loud"] if sent else None)


# --- repairs --------------------------------------------------------------------------------------

GOOD_CLOCK = {ClockRepairResult.HELD}
GOOD_ACCOUNT = {RepairResult.HELD}
GOOD_WEDGE = {WedgeResult.HELD, WedgeResult.CLEARED}


def _account(result: RepairResult) -> AccountReport:
    record = AccountRepairRecord(
        at=NOW, result=result, target="F0F000000001", writes=(), before={}, after={}, pending_verify=(), detail=""
    )
    return AccountReport(account="1000001", shown="..001", record=record, names={}, window_ends_at=NOW + 10, latch=None)


def _wedge(result: WedgeResult) -> WedgeReport:
    pressed = {WedgeResult.PRESSED, WedgeResult.HELD, WedgeResult.DID_NOT_HOLD, WedgeResult.NOT_VERIFIED}
    after = AfterPress.STANDBY if result in pressed else AfterPress.PLAYING if result is WedgeResult.WOKE else None
    record = WedgeRecord(at=NOW, name="Kitchen", account="1000001", result=result, after=after)
    return WedgeReport(device_id="F0F000000001", speaker="Kitchen", record=record, words=latch_words(()), zone="")


def _clock(result: ClockRepairResult) -> ClockReport:
    record = ClockRepairRecord(
        at=NOW, result=result, clock_before=1, source="ntp.example", clock_after=NOW, detail="", reported=False
    )
    return ClockReport(device_id="F0F000000001", speaker="Kitchen", record=record, window_ends_at=NOW + 10)


@pytest.mark.parametrize("result", list(ClockRepairResult))
def test_a_clock_repair_counts_as_failed_unless_it_worked_a_dry_run_included(result: ClockRepairResult) -> None:
    assert _clock(result).worked is (result in GOOD_CLOCK)


@pytest.mark.parametrize("result", list(RepairResult))
def test_a_preset_repair_counts_as_failed_unless_it_worked_a_dry_run_included(result: RepairResult) -> None:
    assert _account(result).worked is (result in GOOD_ACCOUNT)


@pytest.mark.parametrize("result", list(WedgeResult))
def test_a_wedge_repair_counts_as_failed_unless_it_worked_a_dry_run_included(result: WedgeResult) -> None:
    assert _wedge(result).worked is (result in GOOD_WEDGE)


def test_on_error_only_the_failed_repair_is_sent_and_the_other_is_not_named() -> None:
    held = _clock(ClockRepairResult.HELD)
    failed = replace(_clock(ClockRepairResult.DID_NOT_HOLD), device_id="F0F000000002", speaker="Hall")
    reports = RepairReports(clock=(held, failed))
    quiet, loud = (
        with_routed_repairs(Routed(message=None), switches=s, reports=reports, site="home", tz=UTC)
        for s in (QUIET, LOUD)
    )
    assert quiet.clock_repairs == (failed.key,)
    assert quiet.message is not None
    assert "Hall" in quiet.message.body
    assert "Kitchen" not in quiet.message.body
    assert loud.clock_repairs == (held.key, failed.key)


@pytest.mark.parametrize(
    "reports",
    [
        pytest.param(RepairReports(clock=(_clock(ClockRepairResult.HELD),)), id="clock"),
        pytest.param(RepairReports(account=(_account(RepairResult.HELD),)), id="presets"),
        pytest.param(RepairReports(wedge=(_wedge(WedgeResult.HELD),)), id="power"),
    ],
)
def test_on_error_a_repair_that_worked_alone_sends_nothing(reports: RepairReports) -> None:
    routed = with_routed_repairs(Routed(message=None), switches=QUIET, reports=reports, site="home", tz=UTC)
    assert routed == Routed(message=None)


# --- the Wi-Fi report -----------------------------------------------------------------------------


def _day(*trouble: Reading, dbm: int = -60) -> list[Reading]:
    return list(filled([reading(at("08:00"), signal_dbm=dbm), *trouble]))


def _hours(kind: Callable[[int], Reading], count: int) -> list[Reading]:
    return [kind(at("09:00") + 60 * minute) for minute in range(60 * count)]


@pytest.mark.parametrize(
    ("samples", "sent"),
    [
        pytest.param(_day(), False, id="a-good-day"),
        pytest.param(_day(silent(at("09:00"))), False, id="one-minute-silent"),
        pytest.param(_day(lost(at("09:00"))), True, id="one-minute-lost"),
        pytest.param(_day(dbm=-85), True, id="very-weak-all-day"),
        pytest.param(_day(dbm=-73), True, id="weak-all-day"),
        pytest.param(_day(dbm=-70), False, id="fair-all-day"),
        pytest.param([replace(r, signal_dbm=None) for r in _day()], True, id="signal-never-named"),
        pytest.param(_day(*_hours(silent, 6)), True, id="long-silent"),
        pytest.param(_day(*_hours(off_wifi, 6)), True, id="long-off-the-wifi"),
        pytest.param(_day(*_hours(check_failed, 14)), True, id="mostly-unknown"),
        pytest.param(_day(*_hours(check_failed, 2)[1:]), False, id="unknown-for-119-minutes"),
        pytest.param(_day(*_hours(check_failed, 2)), True, id="unknown-for-two-hours"),
        pytest.param([r for r in _day() if not at("09:00") <= r.ts < at("11:00")], True, id="two-hours-not-sampled"),
    ],
)
def test_a_report_is_sent_on_error_only_when_a_speaker_was_not_fine(samples: Iterable[Reading], sent: bool) -> None:
    report = report_of({"F0F000000001": _day(), "F0F000000002": samples})
    assert report.tells_of_trouble(settled=None) is sent
    assert (
        with_routed_wifi_report(Routed(message=None), switches=QUIET, report=report, settled=None).wifi_report is sent
    )
    assert with_routed_wifi_report(Routed(message=None), switches=LOUD, report=report, settled=None).wifi_report


@pytest.mark.parametrize(
    ("settled", "sent"),
    [
        pytest.param(date(2026, 12, 1), True, id="unsettled"),
        pytest.param(date(2026, 12, 2), False, id="settled"),
        pytest.param(date(2026, 12, 3), False, id="a-later-day-settled"),
        pytest.param(None, False, id="no-day-on-record"),
    ],
)
def test_an_earlier_day_with_trouble_counts_until_it_is_settled(settled: date | None, *, sent: bool) -> None:
    readings = filled([reading(at("08:00")), lost(at("09:00", date(2026, 12, 2)))], days=4)
    report = report_of({"F0F000000001": readings}, days=4)
    assert report.tells_of_trouble(settled=settled) is sent


def test_the_days_before_a_new_speaker_s_first_sample_are_no_trouble_of_its_own() -> None:
    report = report_of({"F0F000000001": filled([reading(at("08:00"))]), "F0F000000002": _day()}, days=4)
    assert not report.tells_of_trouble(settled=date(2026, 12, 1))


def test_a_day_without_samples_between_two_with_them_is_trouble() -> None:
    before = filled([reading(at("08:00", date(2026, 12, 2)))], last=date(2026, 12, 2))
    report = report_of({"F0F000000001": [*before, *_day()]}, days=4)
    assert report.tells_of_trouble(settled=date(2026, 12, 2))
    assert not report.tells_of_trouble(settled=date(2026, 12, 3))


def test_a_speaker_that_is_no_longer_measured_is_no_trouble() -> None:
    report = report_of({"F0F000000001": _day()})
    [good] = report.speakers
    [bad] = report_of({"F0F000000002": _day(lost(at("09:00")))}).speakers
    assert replace(report, speakers=(good, bad)).tells_of_trouble(settled=None)
    assert not replace(
        report, speakers=(good, replace(bad, left=LeftSet(at("23:59"), date(2026, 12, 4))))
    ).tells_of_trouble(settled=None)


def test_a_report_without_a_single_speaker_is_trouble() -> None:
    assert report_of({}).tells_of_trouble(settled=None)


def test_a_report_that_could_not_be_made_is_sent_on_error_and_not_at_never() -> None:
    not_made = ReportNotMade(site="home", day=date(2026, 12, 4), reason="database is locked")
    carried = [
        with_routed_wifi_report(Routed(message=None), switches=s, report=not_made, settled=None).wifi_report
        for s in (QUIET, LOUD, OFF)
    ]
    assert carried == [True, True, False]


# --- the levels as switches -----------------------------------------------------------------------


def test_the_first_pass_summary_tells_of_no_error_so_on_error_switches_it_off() -> None:
    switches = NotifierSwitches.at_levels(
        dict.fromkeys(MessagePart, MessageLevel.ON_ERROR), muted_kinds=frozenset(), repair_on=True, wifi_on=True
    )
    assert switches.parts == frozenset(MessagePart) - {MessagePart.BASELINE_SUMMARY}
    assert switches.on_error == switches.parts


@pytest.mark.parametrize("part", [p for p in MessagePart if p is not MessagePart.BASELINE_SUMMARY])
@pytest.mark.parametrize(
    ("level", "sends"),
    [(MessageLevel.ALWAYS, (True, True)), (MessageLevel.ON_ERROR, (False, True)), (MessageLevel.NEVER, (False, False))],
)
def test_each_level_sends_a_part_with_and_without_trouble(
    part: MessagePart, level: MessageLevel, sends: tuple[bool, bool]
) -> None:
    switches = NotifierSwitches.at_levels({part: level}, muted_kinds=frozenset(), repair_on=True, wifi_on=True)
    assert (switches.sends(part, trouble=False), switches.sends(part, trouble=True)) == sends
