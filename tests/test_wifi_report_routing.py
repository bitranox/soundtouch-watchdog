"""Which notifier gets the daily Wi-Fi report, and what a delivery settles of it."""

from __future__ import annotations

import pytest
from wifi_samples import report_of

from soundtouch_watchdog.domain.digest import Message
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


def test_a_report_the_hourly_floor_held_back_stays_owed_and_fails_nothing() -> None:
    routed = {"email": Routed(message=ALERT, wifi_report=True)}
    settled = settle(routed, taken=set(), due=DueParts(wifi_report=True), held={"email"})
    assert not settled.wifi_report
    assert settled.complete
