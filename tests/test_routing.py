"""Which notifier carries which message part, and what a delivery settles."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC

import pytest

from soundtouch_watchdog.adapters.config.watchdog import AlertSettings
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, AccountRepairs
from soundtouch_watchdog.domain.account_report import AccountRepairKey, owed_account_reports
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.clock_report import ClockReport, RepairKey, owed_reports
from soundtouch_watchdog.domain.digest import DigestContext, Message
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.policy import Folded
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.routing import (
    DueParts,
    MessagePart,
    MessageRouting,
    NotifierSwitches,
    RepairReports,
    Routed,
    Settled,
    route_digest,
    route_start,
    settle,
    with_routed_notes,
    with_routed_repairs,
)
from soundtouch_watchdog.domain.self_report import CorruptReport, SelfNotes, Start
from soundtouch_watchdog.domain.watch import AlertKey, KeyState

ENDING = AlertSettings().account_ending_chars

K = FindingKind
T0 = 1_789_998_000
ACCOUNT_A = "3a1f9c0e8b2d4f6a8c0e2b4d6f8a1c3e"
ACCOUNT_B = "7d2e4f6a8c0e2b4d6f8a1c3e5a7b9c0d"
KITCHEN, BATH, HALL = "F0F000000001", "F0F000000002", "F0F000000003"
CONTEXT = DigestContext(
    site="home",
    accounts={KITCHEN: ACCOUNT_A, BATH: ACCOUNT_A, HALL: ACCOUNT_B},
    tz=UTC,
    account_ending_chars=ENDING,
)
_MESSAGE = Message(subject="s", body="b", urgent=True)

ALL_ON = NotifierSwitches()
NO_ALERTS = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.ALERTS})
NO_RECOVERIES = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.RECOVERIES})
NO_REPAIRS = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.REPAIRS})
SHORT_MUTED = NotifierSwitches(muted_kinds=frozenset({FindingKind.SHORT}))
UNREACHABLE_MUTED = NotifierSwitches(muted_kinds=frozenset({FindingKind.UNREACHABLE}))


def _due(*alerting: tuple[Finding, KeyState], recovered: tuple[tuple[Finding, KeyState], ...] = ()) -> Folded:
    keys: dict[AlertKey, KeyState] = {}
    for finding, state in (*alerting, *recovered):
        keys[AlertKey.of(finding)] = state
    return Folded(
        keys=keys,
        alerts=tuple(sorted(AlertKey.of(f) for f, _ in alerting)),
        recoveries=tuple(sorted(AlertKey.of(f) for f, _ in recovered)),
        pending=(),
        recheck_at=None,
    )


def _short(subject: str, name: str, detail: str = "button(s) 3 missing on the speaker") -> Finding:
    return Finding(K.SHORT, subject, name, detail)


def _down(subject: str, name: str) -> Finding:
    return Finding(K.UNREACHABLE, subject, name, "did not answer")


def _alert(finding: Finding, *, streak: int = 1, since: int = T0) -> tuple[Finding, KeyState]:
    return finding, replace(KeyState.first(finding, now=since), streak=streak, last_seen_at=T0)


def _recovered(finding: Finding) -> tuple[Finding, KeyState]:
    _, state = _alert(finding)
    return finding, replace(state, streak=0, alerted=True, last_alert_at=T0 - 600, cleared_at=T0)


def test_all_on_carries_every_alerting_kind_and_every_part() -> None:
    assert all(ALL_ON.carries(part) for part in MessagePart)
    assert all(ALL_ON.carries_alert(kind) for kind in FindingKind if kind.alerts)


def test_a_kind_that_never_alerts_is_carried_by_nobody() -> None:
    assert not ALL_ON.carries_alert(FindingKind.UNREGISTERED)


def test_a_muted_kind_is_not_carried_and_neither_is_its_recovery() -> None:
    assert not UNREACHABLE_MUTED.carries_alert(FindingKind.UNREACHABLE)
    assert not UNREACHABLE_MUTED.carries_recovery(FindingKind.UNREACHABLE)
    assert UNREACHABLE_MUTED.carries_alert(FindingKind.SHORT)


def test_a_recovery_needs_the_alert_switch_too() -> None:
    assert not NO_ALERTS.carries_recovery(FindingKind.SHORT)
    assert not NO_RECOVERIES.carries_recovery(FindingKind.SHORT)


def test_the_recovered_note_needs_the_failing_report_switch_too() -> None:
    no_report = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.FAILING_PASSES})
    assert ALL_ON.carries_recovered_note()
    assert not no_report.carries_recovered_note()


def test_a_kind_no_notifier_carries_is_unrouted() -> None:
    routing = MessageRouting(by_notifier={"email": UNREACHABLE_MUTED, "ntfy": NO_ALERTS})
    assert routing.unrouted_kinds() == frozenset({FindingKind.UNREACHABLE})


def test_a_kind_one_notifier_carries_is_routed() -> None:
    routing = MessageRouting(by_notifier={"email": UNREACHABLE_MUTED, "ntfy": ALL_ON})
    assert routing.unrouted_kinds() == frozenset()


@pytest.mark.parametrize(
    ("by_notifier", "unheard"),
    [
        ({"email": ALL_ON}, ()),
        ({"email": NO_ALERTS, "ntfy": NO_REPAIRS}, (K.WEDGED, K.SHORT)),
        ({"email": SHORT_MUTED}, (K.SHORT,)),
        ({"email": SHORT_MUTED, "ntfy": ALL_ON}, ()),
        ({}, (K.WEDGED, K.SHORT)),
    ],
    ids=["heard", "alert-and-report-apart", "one-kind-muted", "muted-for-one-notifier", "no-notifier"],
)
def test_a_repair_is_heard_of_where_one_notifier_carries_its_alert_and_its_report(
    by_notifier: dict[str, NotifierSwitches], unheard: tuple[FindingKind, ...]
) -> None:
    assert MessageRouting(by_notifier=by_notifier).unheard_repairs((K.WEDGED, K.SHORT)) == unheard


def test_an_empty_routing_routes_nothing_away() -> None:
    # check and accept run passes with no notifier: their policy must stay as it is today.
    assert MessageRouting(by_notifier={}).unrouted_kinds() == frozenset()


def test_carriers_lists_the_notifiers_whose_switch_is_on() -> None:
    no_start = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.START})
    routing = MessageRouting(by_notifier={"email": no_start, "ntfy": ALL_ON})
    assert routing.carriers(MessagePart.START) == ("ntfy",)


_ALL_MUTED = NotifierSwitches(
    parts=frozenset({MessagePart.ALERTS}), muted_kinds=frozenset(kind for kind in FindingKind if kind.alerts)
)


@pytest.mark.parametrize(
    ("switches", "silent"),
    [
        (ALL_ON, False),
        (NotifierSwitches(parts=frozenset()), True),
        (_ALL_MUTED, True),
        (NotifierSwitches(parts=frozenset({MessagePart.PASSES_COMPLETE_AGAIN})), True),
        (NotifierSwitches(parts=frozenset({MessagePart.RECOVERIES})), True),
        (NotifierSwitches(parts=frozenset({MessagePart.REPAIRS})), False),
    ],
)
def test_sends_nothing_when_no_notifier_carries_anything(switches: NotifierSwitches, silent: bool) -> None:
    assert MessageRouting(by_notifier={"email": switches}).sends_nothing is silent


def test_route_digest_leaves_out_a_muted_kind_and_says_what_it_carried() -> None:
    folded = _due(_alert(_short(KITCHEN, "Kitchen")), _alert(_down(HALL, "Hall")))
    routed = route_digest(UNREACHABLE_MUTED, folded=folded, context=CONTEXT, first_pass=None)
    assert routed.message is not None
    assert "Hall" not in routed.message.body
    assert "Kitchen" in routed.message.body
    assert [key.kind for key in routed.alerts] == [FindingKind.SHORT]


def test_route_digest_with_nothing_carried_composes_no_message() -> None:
    folded = _due(_alert(_down(HALL, "Hall")))
    assert route_digest(UNREACHABLE_MUTED, folded=folded, context=CONTEXT, first_pass=None).message is None


def test_the_first_pass_summary_is_left_out_when_switched_off() -> None:
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.BASELINE_SUMMARY})
    routed = route_digest(off, folded=_due(), context=CONTEXT, first_pass={})
    assert routed.message is None
    assert routed.first_pass is False


def test_notes_follow_their_switches() -> None:
    corrupt = CorruptReport(moved_to="/s/state.json.corrupt", found_at=0)
    notes = SelfNotes(corrupt=corrupt, recovered=True, failed_in_a_row=4)
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.CORRUPT_STATE})
    routed = with_routed_notes(Routed(message=None), switches=off, notes=notes, site="home", tz=None)
    assert routed.message is not None
    assert "corrupt" not in routed.message.body
    assert (routed.corrupt, routed.recovered) == (False, True)


def test_a_part_is_settled_when_one_notifier_that_carried_it_took_it() -> None:
    folded = _due(_alert(_short(KITCHEN, "Kitchen")))
    key = folded.alerts[0]
    routed = {
        "email": Routed(message=_MESSAGE, alerts=(key,)),
        "ntfy": Routed(message=_MESSAGE, alerts=(key,)),
    }
    settled = settle(routed, taken={"ntfy"}, due=DueParts())
    assert settled.alerts == frozenset({key})
    assert settled.complete


def test_a_part_no_carrier_took_stays_due_and_the_delivery_is_incomplete() -> None:
    folded = _due(_alert(_short(KITCHEN, "Kitchen")))
    key = folded.alerts[0]
    settled = settle({"email": Routed(message=_MESSAGE, alerts=(key,))}, taken=set(), due=DueParts())
    assert settled.alerts == frozenset()
    assert not settled.complete


def test_a_due_part_no_notifier_carries_is_settled_at_once() -> None:
    folded = _due(recovered=(_recovered(_short(BATH, "Bath")),))
    key = folded.recoveries[0]
    due = DueParts(recoveries=frozenset({key}), first_pass=True, corrupt=True, recovered=True)
    settled = settle({}, taken=set(), due=due)
    assert settled.recoveries == frozenset({key})
    assert (settled.first_pass, settled.corrupt, settled.recovered, settled.complete) == (True, True, True, True)


def test_a_due_part_a_carrier_failed_to_deliver_stays_owed() -> None:
    folded = _due(recovered=(_recovered(_short(BATH, "Bath")),))
    key = folded.recoveries[0]
    due = DueParts(corrupt=True, first_pass=True, recovered=True, recoveries=frozenset({key}))
    routed = {"email": Routed(message=_MESSAGE, corrupt=True, first_pass=True, recovered=True, recoveries=(key,))}
    settled = settle(routed, taken=set(), due=due)
    assert not settled.corrupt
    assert not settled.first_pass
    assert not settled.recovered
    assert key not in settled.recoveries
    assert not settled.complete


def test_a_due_part_only_a_held_notifier_carries_stays_owed_and_the_delivery_is_complete() -> None:
    # The hourly floor held email back: what it carries is owed, not "carried by nobody".
    folded = _due(recovered=(_recovered(_short(BATH, "Bath")),))
    key = folded.recoveries[0]
    due = DueParts(corrupt=True, first_pass=True, recovered=True, recoveries=frozenset({key}))
    routed = {"email": Routed(message=_MESSAGE, corrupt=True, first_pass=True, recovered=True, recoveries=(key,))}
    settled = settle(routed, taken=set(), due=due, held={"email"})
    assert (settled.corrupt, settled.first_pass, settled.recovered) == (False, False, False)
    assert key not in settled.recoveries
    assert settled.complete, "nothing was sent, so nothing failed to arrive"


def test_a_part_a_held_notifier_and_a_sent_one_carry_is_settled_by_the_one_that_took_it() -> None:
    routed = {"email": Routed(message=_MESSAGE, corrupt=True), "ntfy": Routed(message=_MESSAGE, corrupt=True)}
    settled = settle(routed, taken={"ntfy"}, due=DueParts(corrupt=True), held={"email"})
    assert settled.corrupt
    assert settled.complete


def test_a_carried_recovery_one_carrier_failed_to_deliver_makes_the_delivery_incomplete() -> None:
    folded = _due(recovered=(_recovered(_short(BATH, "Bath")),))
    key = folded.recoveries[0]
    routed = {"email": Routed(message=_MESSAGE, recoveries=(key,))}
    settled = settle(routed, taken=set(), due=DueParts(recoveries=frozenset({key})))
    assert not settled.complete


def test_a_part_another_notifier_carried_and_took_does_not_settle_for_the_one_that_did_not() -> None:
    routed = {"email": Routed(message=_MESSAGE, corrupt=True), "ntfy": Routed(message=_MESSAGE)}
    settled = settle(routed, taken={"ntfy"}, due=DueParts(corrupt=True))
    assert not settled.corrupt
    assert not settled.complete


_KEY = AlertKey(FindingKind.SERVICE_DOWN, "service")
_REPAIR = RepairKey(KITCHEN, T0)


def _settled(*, alerts: bool = False, recoveries: bool = False, **parts: bool) -> Settled:
    keys = frozenset({_KEY})
    return Settled(
        alerts=keys if alerts else frozenset(),
        recoveries=keys if recoveries else frozenset(),
        first_pass=parts.get("first_pass", False),
        corrupt=parts.get("corrupt", False),
        recovered=parts.get("recovered", False),
        clock_repairs=frozenset({_REPAIR}) if parts.get("repairs", False) else frozenset(),
        account_repairs=frozenset(),
        complete=True,
        wifi_report=parts.get("wifi_report", False),
    )


def test_a_delivery_that_settled_nothing_settled_nothing_even_when_complete() -> None:
    assert not _settled().anything


@pytest.mark.parametrize(
    "settled",
    [
        _settled(alerts=True),
        _settled(recoveries=True),
        _settled(first_pass=True),
        _settled(corrupt=True),
        _settled(recovered=True),
        _settled(repairs=True),
        _settled(wifi_report=True),
    ],
    ids=["alerts", "recoveries", "first_pass", "corrupt", "recovered", "repairs", "wifi_report"],
)
def test_any_one_settled_part_counts_as_something(settled: Settled) -> None:
    assert settled.anything


CORRUPT = CorruptReport(moved_to="/s/state.json.corrupt", found_at=3600)


def test_a_start_message_without_the_corrupt_line_still_says_why_the_gap_is_unknown() -> None:
    start = Start(started_at=7200, last_pass_at=None, state_read=True, corrupt=CORRUPT)
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.CORRUPT_STATE})
    routed = route_start(off, start=start, outage_s=3600, site="home", tz=UTC)
    assert routed.message is not None
    assert "its state file was corrupt" in routed.message.body  # the gap line
    assert "moved aside" not in routed.message.body  # the corrupt line
    assert routed.corrupt is False
    assert not routed.message.urgent


def test_the_corrupt_notice_alone_when_start_is_off() -> None:
    start = Start(started_at=7200, last_pass_at=None, state_read=True, corrupt=CORRUPT)
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.START})
    routed = route_start(off, start=start, outage_s=3600, site="home", tz=UTC)
    assert routed.message is not None
    assert "moved aside" in routed.message.body
    assert routed.corrupt is True


def test_no_start_message_when_neither_is_carried() -> None:
    start = Start(started_at=7200, last_pass_at=3600, state_read=True, corrupt=None)
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.START})
    assert route_start(off, start=start, outage_s=3600, site="home", tz=UTC).message is None


def test_a_notifier_with_every_switch_off_is_never_sent_anything_on_any_path() -> None:
    # NotifierHealth.after raises for a silent notifier it is asked to count, which holds only
    # while no routing path gives such a notifier a message.
    silent = NotifierSwitches(parts=frozenset())
    folded = _due(_alert(_down(HALL, "Hall")), recovered=(_recovered(_short(KITCHEN, "Kitchen")),))
    digest = route_digest(silent, folded=folded, context=CONTEXT, first_pass={})
    notes = SelfNotes(corrupt=CORRUPT, recovered=True, failed_in_a_row=4)
    noted = with_routed_notes(digest, switches=silent, notes=notes, site="home", tz=UTC)
    start = Start(started_at=7200, last_pass_at=None, state_read=True, corrupt=CORRUPT)
    started = route_start(silent, start=start, outage_s=3600, site="home", tz=UTC)
    repaired = with_routed_repairs(digest, switches=silent, reports=_REPORTS, site="home", tz=UTC)
    assert (digest.message, noted.message, started.message, repaired.message) == (None, None, None, None)
    assert (noted.corrupt, noted.recovered, started.corrupt, repaired.clock_repairs) == (False, False, False, ())


# --- clock repair reports -----------------------------------------------------------------------

_HELD = ClockRepairRecord(
    at=T0,
    result=ClockRepairResult.HELD,
    clock_before=T0 - 360_000_000,
    source="ntp.example",
    clock_after=T0 + 20,
    detail="ntp.example rc 0",
    reported=False,
)
_CLOCK_REPORTS: tuple[ClockReport, ...] = owed_reports({KITCHEN: _HELD}, names={KITCHEN: "Kitchen"}, window_s=21_600)
_ACCOUNT_HELD = AccountRepairRecord(
    at=T0,
    result=RepairResult.HELD,
    target=KITCHEN,
    writes=(),
    before={KITCHEN: (), BATH: ()},
    after={KITCHEN: (), BATH: ()},
    pending_verify=(),
    detail="every speaker of the account holds the written buttons",
)
_ACCOUNT_REPORTS = owed_account_reports(
    AccountRepairs(records={ACCOUNT_A: _ACCOUNT_HELD}, views={}),
    names={KITCHEN: "Kitchen", BATH: "Bath"},
    window_s=21_600,
    ending_chars=ENDING,
)
_REPORTS = RepairReports(clock=_CLOCK_REPORTS, account=_ACCOUNT_REPORTS)
_ACCOUNT_REPAIR = AccountRepairKey(ACCOUNT_A, T0)


def test_a_notifier_that_carries_repairs_is_sent_each_report_after_its_digest() -> None:
    digest = route_digest(ALL_ON, folded=_due(_alert(_short(BATH, "Bath"))), context=CONTEXT, first_pass=None)
    routed = with_routed_repairs(digest, switches=ALL_ON, reports=_REPORTS, site="home", tz=UTC)
    assert routed.message is not None
    body = routed.message.body
    assert body.index("Bath") < body.index("Kitchen: held")
    assert routed.clock_repairs == (_REPAIR,)
    assert routed.account_repairs == (_ACCOUNT_REPAIR,)
    assert "Preset repairs:" in body
    assert body.index("Kitchen: held") < body.index("Preset repairs:")
    assert routed.alerts == digest.alerts


def test_the_repairs_switch_leaves_the_reports_out() -> None:
    routed = with_routed_repairs(Routed(message=None), switches=NO_REPAIRS, reports=_REPORTS, site="home", tz=None)
    assert routed.message is None
    assert routed.clock_repairs == ()
    assert routed.account_repairs == ()


def test_an_account_report_one_carrier_took_is_settled_and_one_held_back_stays_owed() -> None:
    carried = Routed(message=_MESSAGE, account_repairs=(_ACCOUNT_REPAIR,))
    due = DueParts(account_repairs=frozenset({_ACCOUNT_REPAIR}))
    took = settle({"email": carried, "ntfy": carried}, taken={"ntfy"}, due=due)
    assert (took.account_repairs, took.complete, took.anything) == (frozenset({_ACCOUNT_REPAIR}), True, True)
    held = settle({"email": carried}, taken=set(), due=due, held={"email"})
    assert held.account_repairs == frozenset()
    lost = settle({"email": carried, "ntfy": Routed(message=_MESSAGE)}, taken={"ntfy"}, due=due)
    assert (lost.account_repairs, lost.complete) == (frozenset(), False)


def test_an_account_report_no_notifier_carries_is_settled_at_once() -> None:
    due = DueParts(account_repairs=frozenset({_ACCOUNT_REPAIR}))
    settled = settle({"email": Routed(message=None)}, taken=set(), due=due)
    assert settled.account_repairs == frozenset({_ACCOUNT_REPAIR})
    assert settled.anything


def test_a_report_one_carrier_took_is_settled() -> None:
    carried = Routed(message=_MESSAGE, clock_repairs=(_REPAIR,))
    routed = {"email": carried, "ntfy": carried}
    settled = settle(routed, taken={"ntfy"}, due=DueParts(clock_repairs=frozenset({_REPAIR})))
    assert settled.clock_repairs == frozenset({_REPAIR})
    assert settled.complete


def test_a_report_no_carrier_took_stays_owed_and_the_delivery_is_incomplete() -> None:
    routed = {"email": Routed(message=_MESSAGE, clock_repairs=(_REPAIR,)), "ntfy": Routed(message=_MESSAGE)}
    settled = settle(routed, taken={"ntfy"}, due=DueParts(clock_repairs=frozenset({_REPAIR})))
    assert settled.clock_repairs == frozenset()
    assert not settled.complete


def test_a_report_no_notifier_carries_is_settled_at_once() -> None:
    settled = settle({"email": Routed(message=None)}, taken=set(), due=DueParts(clock_repairs=frozenset({_REPAIR})))
    assert settled.clock_repairs == frozenset({_REPAIR})
    assert settled.complete
    assert settled.anything


#: The parts that reach no notifier on their own: a recovery needs its alert, and "passes complete
#: again" needs the failing report. Every other part, a part added later included, does.
_NEED_ANOTHER_PART = frozenset({MessagePart.RECOVERIES, MessagePart.PASSES_COMPLETE_AGAIN})


def test_every_part_counts_toward_a_notifier_carrying_something_by_its_own_rule() -> None:
    # A part added later is counted by the rule that carries it, never left out of a hand-made list.
    for part in MessagePart:
        alone = NotifierSwitches(parts=frozenset({part}))
        delivers = part not in _NEED_ANOTHER_PART
        assert (alone.delivers(part), alone.silent) == (delivers, not delivers), part


def test_the_repairs_switch_keeps_a_notifier_from_silence_only_while_a_repair_is_on() -> None:
    # Owner 2026-10-21 (O3): with every repair off no repair report can be made, so a notifier
    # with every other switch off is silent again, as before the repairs switch existed.
    only_repairs = frozenset({MessagePart.REPAIRS})
    assert NotifierSwitches(parts=only_repairs, repair_on=False).silent
    assert not NotifierSwitches(parts=only_repairs, repair_on=True).silent
    assert MessageRouting(by_notifier={"email": NotifierSwitches(parts=only_repairs, repair_on=False)}).sends_nothing
    # Every other part still counts with every repair off.
    assert not NotifierSwitches(parts=frozenset({MessagePart.ALERTS}), repair_on=False).silent
