"""Delivering one message through every configured notifier (plan decision 9).

Delivered means at least one notifier took it; every notifier's consecutive failures are counted
in the health the state keeps, and one structured log line says who took it and who did not.
"""

from __future__ import annotations

import logging
from dataclasses import fields
from typing import TYPE_CHECKING

import httpx2
import pytest
from pydantic import SecretStr

from soundtouch_watchdog.adapters.config.watchdog import NtfySettings
from soundtouch_watchdog.adapters.memory.serve import SpyNotifier
from soundtouch_watchdog.adapters.notifiers import NtfyNotifier
from soundtouch_watchdog.application.delivery import Delivery, deliver_each
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.notify import NotifierHealth, NotifierStreak, Reached, SendOutcome, notifier_findings
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope, fold
from soundtouch_watchdog.domain.spoken import ENGLISH
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Sequence

DELIVERY_LOGGER = "soundtouch_watchdog.application.delivery"
MESSAGE = Message(subject="[home] soundtouch-watchdog: 1 alert", body="BODY-SENTINEL line one\nline two", urgent=True)
POLICY = AlertPolicy(
    thresholds=dict.fromkeys(FindingKind, 3),
    cooldown_s=3600,
    confirm_hold_s=0,
    unreachable_scope=UnreachableScope.SPEAKER,
)
NAMES = ("email", "ntfy")
NOTHING_SEEN = Observed(
    speakers={},
    device_list=False,
    registry=False,
    registry_read=False,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=False,
)


def _deliver_to_all(notifiers: Sequence[SpyNotifier | NtfyNotifier]) -> Delivery:
    return deliver_each({notifier.name: MESSAGE for notifier in notifiers}, notifiers, words=ENGLISH)


def _delivery_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == DELIVERY_LOGGER]


def test_deliver_each_sends_each_notifier_its_own_message_and_tries_no_other() -> None:
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    first = Message(subject="a", body="a", urgent=True)
    delivery = deliver_each({"email": first}, (email, ntfy), words=ENGLISH)
    assert email.sent == [first]
    assert ntfy.sent == []
    assert set(delivery.outcomes) == {"email"}


def test_one_notifier_failing_and_one_working_is_delivered_but_not_by_all() -> None:
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy", fails_with="timed out")
    delivery = _deliver_to_all((email, ntfy))
    assert delivery.delivered
    assert not delivery.all_delivered
    assert email.sent == [MESSAGE]
    assert ntfy.sent == [MESSAGE]
    assert delivery.outcomes == {"email": SendOutcome.sent(), "ntfy": SendOutcome.failed("timed out")}


def test_a_message_one_recipient_has_is_delivered_but_not_by_all() -> None:
    some = SendOutcome.failed("550", reached=Reached(count=1, of=2))
    delivery = Delivery(outcomes={"email": some})
    assert delivery.delivered
    assert not delivery.all_delivered


def test_every_notifier_failing_is_not_delivered() -> None:
    notifiers = (SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy", fails_with="timed out"))
    delivery = _deliver_to_all(notifiers)
    assert not delivery.delivered
    assert not delivery.all_delivered


def test_every_notifier_working_is_delivered_by_all() -> None:
    delivery = _deliver_to_all((SpyNotifier("email"), SpyNotifier("ntfy")))
    assert delivery.delivered
    assert delivery.all_delivered


def test_no_notifier_delivers_nothing() -> None:
    delivery = _deliver_to_all(())
    assert not delivery.delivered
    assert not delivery.all_delivered


def test_two_notifiers_of_one_name_are_refused() -> None:
    # The name is the health's key and the finding's subject: two under one name would share both.
    with pytest.raises(ValueError, match="ntfy"):
        _deliver_to_all((SpyNotifier("ntfy"), SpyNotifier("ntfy")))


def test_a_delivery_carries_no_health_so_the_health_has_one_way_to_be_recorded() -> None:
    # The caller records the health over the state as it loads under the lock taken again; a
    # health computed here from an earlier copy would be a second, stale answer to record.
    assert [f.name for f in fields(Delivery)] == ["outcomes", "spent_s"]
    before = NotifierHealth.empty().after(
        {"email": SendOutcome.failed("refused"), "ntfy": SendOutcome.sent()}, configured=NAMES
    )
    delivery = _deliver_to_all((SpyNotifier("email"), SpyNotifier("ntfy", fails_with="timed out")))
    after = before.after(delivery.outcomes, configured=NAMES)
    assert after.streaks == {"ntfy": NotifierStreak(failures=1, last_reason="timed out")}


def test_three_failed_deliveries_make_a_notifier_failing_alert_sent_through_the_one_that_works() -> None:
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy", fails_with="the ntfy server answered HTTP 503")
    health = NotifierHealth.empty()
    for _ in range(3):
        health = health.after(_deliver_to_all((email, ntfy)).outcomes, configured=NAMES)
    folded = fold({}, notifier_findings(health, policy=POLICY), NOTHING_SEEN, now=100, policy=POLICY)
    assert folded.alerts == (AlertKey(FindingKind.NOTIFIER_FAILING, "notifier:ntfy"),)


def test_one_log_line_names_each_notifier_and_whether_it_took_the_message(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=DELIVERY_LOGGER)
    _deliver_to_all((SpyNotifier("email"), SpyNotifier("ntfy", fails_with="timed out")))
    (record,) = _delivery_records(caplog)
    logged = record.__dict__
    assert logged["delivery_notifiers"] == {"email": "ok", "ntfy": "failed"}
    assert logged["delivery_reasons"] == {"ntfy": "timed out"}
    assert logged["delivery_delivered"] is True
    assert logged["delivery_all"] is False
    assert record.levelno == logging.WARNING


def test_a_delivery_every_notifier_took_logs_at_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=DELIVERY_LOGGER)
    _deliver_to_all((SpyNotifier("email"),))
    (record,) = _delivery_records(caplog)
    assert record.levelno == logging.INFO


def test_the_log_line_holds_neither_the_body_nor_the_subject(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger=DELIVERY_LOGGER)
    _deliver_to_all((SpyNotifier("email"), SpyNotifier("ntfy", fails_with="x")))
    (record,) = _delivery_records(caplog)
    everything = record.getMessage() + repr(record.__dict__)
    assert "BODY-SENTINEL" not in everything
    assert MESSAGE.subject not in everything


def test_a_delivery_is_a_value() -> None:
    assert Delivery(outcomes={"ntfy": SendOutcome.sent()}) == Delivery(outcomes={"ntfy": SendOutcome.sent()})


class _BrokenTransport(httpx2.BaseTransport):
    """A transport that raises what no notifier expects: an exception outside httpx's own."""

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError(f"broken while sending to {request.url}")


def test_a_notifier_that_raises_is_a_failed_outcome_and_the_next_one_is_still_tried(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The real ntfy notifier, made to raise past its own handlers: the port forbids it, but one
    # raising notifier must not keep the message from the notifiers after it.
    settings = NtfySettings(server="https://ntfy.example", topic="t", token=SecretStr("SECRET-TOKEN"), timeout_s=5)
    ntfy = NtfyNotifier(settings, transport=_BrokenTransport)
    email = SpyNotifier("email")
    caplog.set_level(logging.INFO, logger=DELIVERY_LOGGER)
    delivery = _deliver_to_all((ntfy, email))
    assert email.sent == [MESSAGE]
    assert delivery.delivered
    assert delivery.outcomes == {
        "ntfy": SendOutcome.failed("the notifier raised RuntimeError"),
        "email": SendOutcome.sent(),
    }
    raised = [record for record in _delivery_records(caplog) if record.levelno == logging.ERROR]
    assert [record.__dict__["delivery_notifier"] for record in raised] == ["ntfy"]
    (record,) = raised
    # The message that reaches every handler still names the type alone; the traceback
    # (for whoever debugs it) is kept apart, in its own field, never the secret token.
    assert (
        record.getMessage()
        == "notifier ntfy raised RuntimeError instead of answering with an outcome; the others are still tried"
    )
    traceback_text = record.__dict__["delivery_traceback"]
    assert "RuntimeError" in traceback_text
    assert "broken while sending to" in traceback_text
    assert "SECRET-TOKEN" not in traceback_text


def test_a_raising_notifier_s_traceback_keeps_the_host_but_cuts_the_rest_of_its_url(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The exception text path is scrubbed the same way serve's own failing-pass traceback is
    # (without_url_secrets): the host stays (it says which peer failed), the rest does not.
    def broken(_message: Message) -> None:
        raise RuntimeError("could not reach https://user:pw@hc.example:8443/ping/SECRET-TOKEN?k=1 in time")

    caplog.set_level(logging.ERROR, logger=DELIVERY_LOGGER)
    _deliver_to_all((SpyNotifier("ntfy", on_send=broken),))
    (record,) = [record for record in _delivery_records(caplog) if record.levelno == logging.ERROR]
    traceback_text = record.__dict__["delivery_traceback"]
    assert "hc.example:8443" in traceback_text
    assert "user:pw" not in traceback_text
    assert "SECRET-TOKEN" not in traceback_text
    assert "k=1" not in traceback_text


def test_a_notifier_that_raises_alone_is_not_delivered() -> None:
    def broken(_message: Message) -> None:
        raise OSError("disk gone")

    delivery = _deliver_to_all((SpyNotifier("ntfy", on_send=broken),))
    assert not delivery.delivered
    assert delivery.outcomes == {"ntfy": SendOutcome.failed("the notifier raised OSError")}
