"""Which notifier gets the daily Wi-Fi report, and what a delivery settles of it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC

import pytest
from wifi_samples import report_of

from soundtouch_watchdog.application.floor_gate import FloorKind, FloorPolicy, Floors, floors_after, gate
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.floor import MessageFloor
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.routing import (
    DueParts,
    NotifierSwitches,
    Routed,
    settle,
    with_routed_wifi_report,
)

pytestmark = pytest.mark.os_agnostic

ALERT = Message(subject="[home] soundtouch-watchdog: 1 alert", body="An alert.\n", urgent=True)
REPORT = report_of({})
EVERYTHING = NotifierSwitches()
NO_REPORT = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.WIFI_REPORT})


def test_the_report_rides_after_what_the_notifier_is_told_anyway() -> None:
    routed = with_routed_wifi_report(Routed(message=ALERT, corrupt=True), switches=EVERYTHING, report=REPORT)
    assert routed.message is not None
    assert routed.message.subject.startswith(ALERT.subject)
    assert "Wi-Fi 2026-12-04" in routed.message.subject
    assert routed.message.body.startswith(ALERT.body)
    assert routed.message.urgent
    assert routed.wifi_report
    assert routed.corrupt


def test_a_notifier_with_nothing_else_to_say_is_sent_the_report_alone() -> None:
    routed = with_routed_wifi_report(Routed(message=None), switches=EVERYTHING, report=REPORT)
    assert routed.message is not None
    assert not routed.message.urgent
    assert routed.wifi_report


def test_a_notifier_whose_switch_is_off_keeps_its_message_as_it_was() -> None:
    quiet = Routed(message=ALERT)
    assert with_routed_wifi_report(quiet, switches=NO_REPORT, report=REPORT) == quiet


def test_without_a_report_nothing_changes() -> None:
    quiet = Routed(message=None)
    assert with_routed_wifi_report(quiet, switches=EVERYTHING, report=None) == quiet


def test_one_carrier_that_took_it_settles_the_report() -> None:
    routed = {"email": Routed(message=ALERT, wifi_report=True), "ntfy": Routed(message=ALERT, wifi_report=True)}
    settled = settle(routed, taken={"email"}, due=DueParts(wifi_report=True))
    assert settled.wifi_report
    assert settled.complete


def test_a_report_only_the_other_notifier_carried_stays_owed_when_that_one_failed() -> None:
    routed = {"email": Routed(message=ALERT, wifi_report=True), "ntfy": Routed(message=ALERT)}
    settled = settle(routed, taken={"ntfy"}, due=DueParts(wifi_report=True))
    assert not settled.wifi_report
    assert not settled.complete


def test_a_report_due_that_nobody_carried_is_settled_like_any_other_part() -> None:
    settled = settle({"email": Routed(message=ALERT)}, taken={"email"}, due=DueParts(wifi_report=True))
    assert settled.wifi_report


def test_a_notifier_that_reached_only_some_of_its_recipients_settles_the_report_and_nothing_else() -> None:
    routed = {"email": Routed(message=ALERT, corrupt=True, first_pass=True, wifi_report=True)}
    due = DueParts(corrupt=True, first_pass=True, wifi_report=True)
    settled = settle(routed, taken=set(), due=due, reached={"email"})
    assert settled.wifi_report
    assert not settled.corrupt
    assert not settled.first_pass
    # The failed send holds the heartbeat back as any other does.
    assert not settled.complete


POLICY = FloorPolicy(interval_s=3600, site="home", tz=UTC)
SHUT = MessageFloor(last_sent_at=1000)


def _report_after(message: Message | None) -> dict[str, Routed]:
    routed = Routed(message=message, corrupt=message is not None)
    return {"email": with_routed_wifi_report(routed, switches=EVERYTHING, report=REPORT)}


def test_the_report_goes_out_while_the_message_floor_is_shut_and_leaves_that_floor_as_it_was() -> None:
    floors = Floors(messages={"email": SHUT}, starts={})
    gated = gate(_report_after(None), floors, kind=FloorKind.MESSAGE, now=1060, policy=POLICY)
    assert not gated.held
    assert "Wi-Fi 2026-12-04" in gated.messages["email"].subject
    after = floors_after(floors, gated, taken=["email"], at=1060, named=False)
    assert dict(after.messages) == {"email": SHUT}


def test_a_report_sent_alone_shuts_no_floor_for_the_alert_after_it() -> None:
    floors = Floors(messages={}, starts={})
    gated = gate(_report_after(None), floors, kind=FloorKind.MESSAGE, now=1060, policy=POLICY)
    after = floors_after(floors, gated, taken=["email"], at=1060, named=False)
    alert = gate({"email": Routed(message=ALERT)}, after, kind=FloorKind.MESSAGE, now=1061, policy=POLICY)
    assert alert.messages == {"email": ALERT}


def test_what_is_due_beside_the_report_goes_with_it_and_starts_the_message_floor() -> None:
    floors = Floors(messages={"email": SHUT}, starts={})
    gated = gate(_report_after(ALERT), floors, kind=FloorKind.MESSAGE, now=1060, policy=POLICY)
    assert gated.messages["email"].body.startswith(ALERT.body)
    after = floors_after(floors, gated, taken=["email"], at=1060, named=False)
    assert dict(after.messages) == {"email": MessageFloor(last_sent_at=1060)}


def test_a_report_sent_alone_names_what_both_floors_held_and_restarts_neither() -> None:
    held = Floors(
        messages={"email": SHUT.holding("passes fail", at=1010)},
        starts={"email": SHUT.holding("started", at=1020)},
    )
    gated = gate(_report_after(None), held, kind=FloorKind.MESSAGE, now=1060, policy=POLICY)
    assert "passes fail" in gated.messages["email"].body
    assert "started" in gated.messages["email"].body
    after = floors_after(held, gated, taken=["email"], at=1060, named=False)
    assert dict(after.messages) == {"email": SHUT}
    assert dict(after.starts) == {"email": SHUT}


def test_what_rode_with_a_refused_report_goes_past_a_shut_floor_but_a_note_alone_waits_for_it() -> None:
    floors = Floors(messages=dict.fromkeys(("email", "ntfy"), SHUT.holding("passes fail", at=1010)), starts={})
    rest = {"email": Routed(message=ALERT), "ntfy": Routed(message=None)}
    policy = replace(POLICY, past_floor=True)
    gated = gate(rest, floors, kind=FloorKind.MESSAGE, now=1060, policy=policy)
    assert list(gated.messages) == ["email"]
    assert not gated.held
    assert "passes fail" in gated.messages["email"].body


def test_a_second_gating_of_the_same_pass_replaces_what_it_sent_and_leaves_the_others() -> None:
    first = gate(
        {"email": Routed(message=ALERT, wifi_report=True), "ntfy": Routed(message=ALERT)},
        Floors(messages={"ntfy": SHUT}, starts={}),
        kind=FloorKind.MESSAGE,
        now=1060,
        policy=POLICY,
    )
    started = Floors(messages={}, starts={"email": MessageFloor().holding("started", at=1010)})
    note = gate({"email": Routed(message=None)}, started, kind=FloorKind.MESSAGE, now=1060, policy=POLICY)
    both = first.then(note)
    assert not both.routed["email"].wifi_report
    assert both.messages == note.messages
    assert list(both.messages) == ["email"]
    assert both.held == {"ntfy"}


def test_a_report_not_taken_leaves_the_floors_and_what_they_hold() -> None:
    held = Floors(messages={"email": SHUT.holding("passes fail", at=1010)}, starts={})
    gated = gate(_report_after(None), held, kind=FloorKind.MESSAGE, now=1060, policy=POLICY)
    assert floors_after(held, gated, taken=[], at=1060, named=False) == held
