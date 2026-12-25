"""The email notifier over the existing email adapter, driven through btx_lib_mail's Transport seam.

No socket and no patched smtplib: a Transport double records what would have gone out, or refuses
the way an SMTP server does, and the notifier turns a refusal into a failed outcome.
"""

from __future__ import annotations

import base64
import smtplib
import socket
import threading
import time
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from typing import IO, TYPE_CHECKING, cast

import pytest
from pydantic import SecretStr

from soundtouch_watchdog.adapters.email import EmailConfig
from soundtouch_watchdog.adapters.memory.site import ManualMonotonic
from soundtouch_watchdog.adapters.notifiers import EmailNotifier, email_configured
from soundtouch_watchdog.adapters.notifiers.email import SendTiming, run_in_worker
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.notify import Reached, SendOutcome

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from email.message import EmailMessage

    from btx_lib_mail.lib_mail import DeliveryOptions

PASSWORD = "PW-SENTINEL-4711"
#: One send's budget; the fakes here answer at once.
BUDGET_S = 60.0
#: How long a test waits for a thread it started; never the bound under test.
JOIN_S = 10.0
MESSAGE = Message(
    subject="[K\u00fcche] soundtouch-watchdog: 1 alert", body="Site\n  service-down\n    Fix: look", urgent=True
)
CONFIG = EmailConfig(
    smtphosts=["smtp.example.com:587"],
    from_address="watchdog@example.com",
    recipients=["owner@example.com", "second@example.com"],
    smtp_username="watchdog",
    smtp_password=SecretStr(PASSWORD),
)


def _changed(changes: dict[str, object], base: EmailConfig = CONFIG) -> EmailConfig:
    """``base`` with ``changes`` applied, refusing a name that is not an EmailConfig field.

    ``model_copy`` validates nothing, so a misspelt or renamed field would be ignored silently and
    the test would run on ``base`` unchanged.
    """
    unknown = sorted(set(changes) - set(EmailConfig.model_fields))
    assert not unknown, f"not EmailConfig fields: {unknown}"
    return base.model_copy(update=changes)


@dataclass
class _Sent:
    host: str
    sender: str
    recipient: str
    mail: EmailMessage


@dataclass
class RecordingTransport:
    """Records each delivery; refuses every one with ``failure`` when it is set."""

    failure: Exception | None = None
    sent: list[_Sent] = field(default_factory=lambda: [])

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        if self.failure is not None:
            raise self.failure
        mail = BytesParser(policy=policy.default).parsebytes(message.read())
        self.sent.append(_Sent(host, sender, recipient, mail))


def test_the_message_goes_to_every_configured_recipient_with_its_subject_and_plain_body() -> None:
    transport = RecordingTransport()
    outcome = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=transport).send(MESSAGE)
    assert outcome.ok
    assert [sent.recipient for sent in transport.sent] == ["owner@example.com", "second@example.com"]
    mail = transport.sent[0].mail
    assert mail["Subject"] == MESSAGE.subject
    body = mail.get_body(preferencelist=("plain",))
    assert body is not None
    # Mail travels with CRLF line ends; the lines are the message's.
    assert cast("str", body.get_content()).splitlines() == MESSAGE.body.splitlines()
    assert {sent.host for sent in transport.sent} == {"smtp.example.com:587"}
    assert {sent.sender for sent in transport.sent} == {"watchdog@example.com"}


def test_a_refusing_server_is_a_failed_outcome_saying_why() -> None:
    transport = RecordingTransport(failure=smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication failed"))
    outcome = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=transport).send(MESSAGE)
    assert not outcome.ok
    reason = outcome.reason or ""
    assert "smtp.example.com:587" in reason
    assert "535" in reason


def test_a_failed_outcome_never_holds_the_password_in_any_form_it_was_sent_in() -> None:
    # A server that quotes the AUTH exchange back quotes the password's base64 forms.
    plain = base64.b64encode(f"\0watchdog\0{PASSWORD}".encode()).decode()
    login = base64.b64encode(PASSWORD.encode()).decode()
    reply = f"5.7.8 bad {plain} {login} {PASSWORD}".encode()
    outcome = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=RecordingTransport(failure=smtplib.SMTPAuthenticationError(535, reply))
    ).send(MESSAGE)
    reason = outcome.reason or ""
    assert not outcome.ok
    for form in (PASSWORD, plain, login):
        assert form not in reason


_PLAIN_FORM = base64.b64encode(f"\0watchdog\0{PASSWORD}".encode()).decode()
_LOGIN_FORM = base64.b64encode(PASSWORD.encode()).decode()


@pytest.mark.parametrize(
    "echo",
    [_LOGIN_FORM.rstrip("="), _PLAIN_FORM[:20] + "\r\n " + _PLAIN_FORM[20:], _LOGIN_FORM[:12]],
    ids=["unpadded", "wrapped", "truncated"],
)
def test_a_failed_outcome_never_holds_a_reshaped_base64_form_of_the_password(echo: str) -> None:
    # A server need not quote the AUTH string byte for byte: it may drop the padding, wrap a long
    # reply line, or cut the echo short, and each still decodes to the password's bytes.
    reply = f"5.7.8 bad {echo} rest".encode()
    outcome = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=RecordingTransport(failure=smtplib.SMTPAuthenticationError(535, reply))
    ).send(MESSAGE)
    reason = outcome.reason or ""
    compact = "".join(echo.split())
    assert not outcome.ok
    assert "[redacted] rest" in reason
    for start in range(len(compact) - 7):
        assert compact[start : start + 8] not in reason


def test_a_failed_outcome_does_not_name_the_recipients() -> None:
    # The reason becomes the detail of a notifier-failing alert, which may go to a public ntfy topic.
    refusal = smtplib.SMTPRecipientsRefused({"owner@example.com": (550, b"5.1.1 <owner@example.com> unknown")})
    outcome = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=RecordingTransport(failure=refusal)).send(MESSAGE)
    reason = outcome.reason or ""
    assert not outcome.ok
    assert "owner@example.com" not in reason
    assert "second@example.com" not in reason


def test_a_failed_outcome_names_no_address_of_the_send_in_any_letter_case() -> None:
    # A server may echo an address in its own letter case; the sender and the SMTP login are as
    # personal as the recipients.
    reply = b"5.1.1 <OWNER@Example.COM> unknown, relay for Watchdog@EXAMPLE.com denied to WATCHDOG"
    outcome = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=RecordingTransport(failure=smtplib.SMTPDataError(550, reply))
    ).send(MESSAGE)
    reason = outcome.reason or ""
    assert not outcome.ok
    for address in ("owner@example.com", "watchdog@example.com", "watchdog"):
        assert address not in reason.lower()
    for placeholder in ("<recipient>", "<sender>", "<smtp username>"):
        assert placeholder in reason


@pytest.mark.parametrize("invisible", ["\u00ad", "\u200b"], ids=["soft-hyphen", "zero-width-space"])
def test_an_invisible_character_inside_an_echoed_recipient_does_not_let_it_through(invisible: str) -> None:
    # The reason is stripped of invisible characters before it is kept; were the addresses
    # replaced first, the stripping would join the address back together afterwards.
    reply = f"5.1.1 <owner@exa{invisible}mple.com> unknown".encode()
    outcome = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=RecordingTransport(failure=smtplib.SMTPDataError(550, reply))
    ).send(MESSAGE)
    reason = outcome.reason or ""
    assert not outcome.ok
    assert "owner@example.com" not in reason
    assert "<recipient>" in reason


def test_a_recipient_followed_by_a_dot_and_a_word_is_still_redacted() -> None:
    # The lookahead a login needs (so it does not rewrite the host name it begins) must not
    # also apply to a full address, which already names its own host: unrelated trailing prose
    # straight after the address (no space) must not let it through unredacted.
    reply = b"550 owner@example.com.Retry later"
    outcome = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=RecordingTransport(failure=smtplib.SMTPDataError(550, reply))
    ).send(MESSAGE)
    reason = outcome.reason or ""
    assert not outcome.ok
    assert "owner@example.com" not in reason
    assert "<recipient>" in reason


def test_a_short_smtp_login_does_not_rewrite_a_host_name_it_begins() -> None:
    config = _changed({"smtp_username": "mail"})
    reply = b"5.7.1 relay denied by mail.example.com for mail"
    outcome = EmailNotifier(
        config, budget_s=BUDGET_S, transport=RecordingTransport(failure=smtplib.SMTPDataError(554, reply))
    ).send(MESSAGE)
    reason = outcome.reason or ""
    assert "mail.example.com" in reason
    assert reason.endswith("for <smtp username>")


def test_a_password_with_a_run_of_spaces_is_still_redacted_once_the_reply_is_folded() -> None:
    # The reply is folded onto one line before the secrets are removed: each secret is folded
    # the same way, or a password with two spaces in a row would no longer match.
    config = _changed({"smtp_password": SecretStr("pw  with  spaces")})
    reply = b"5.7.8 bad pw  with  spaces"
    outcome = EmailNotifier(
        config, budget_s=BUDGET_S, transport=RecordingTransport(failure=smtplib.SMTPAuthenticationError(535, reply))
    ).send(MESSAGE)
    reason = outcome.reason or ""
    assert "with" not in reason
    assert "[redacted]" in reason


@dataclass
class RefusingOneTransport(RecordingTransport):
    """Refuses one recipient and takes the mail for every other."""

    refused: str = "second@example.com"

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        if recipient == self.refused:
            raise smtplib.SMTPRecipientsRefused({recipient: (550, b"no such user")})
        super().deliver(host=host, sender=sender, recipient=recipient, message=message, delivery=delivery)


def test_a_send_one_recipient_of_two_refused_is_delivered_and_says_which_one_is_missing() -> None:
    outcome = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=RefusingOneTransport()).send(MESSAGE)
    assert outcome.delivered
    assert not outcome.ok
    assert outcome.reached == Reached(count=1, of=2)
    reason = outcome.reason or ""
    # Its place in the list, never the address: the reason may go to a public ntfy topic.
    assert reason.startswith("no mail for number 2 in [email] recipients: every SMTP host refused: ")
    assert "second@example.com" not in reason


def test_a_recipient_listed_twice_counts_once() -> None:
    twice = _changed({"recipients": ["owner@example.com", "OWNER@example.com", "second@example.com"]})
    outcome = EmailNotifier(twice, budget_s=BUDGET_S, transport=RefusingOneTransport()).send(MESSAGE)
    assert outcome.reached == Reached(count=1, of=2)


def test_a_send_every_host_refused_reached_nobody() -> None:
    refusing = RecordingTransport(failure=ConnectionRefusedError("refused"))
    outcome = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=refusing).send(MESSAGE)
    assert outcome.reached is None
    assert not outcome.delivered
    assert (outcome.reason or "").startswith("every SMTP host refused")


def test_a_send_given_up_at_its_budget_says_how_many_it_had_reached() -> None:
    def given_up(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        del within_s
        send()
        return None

    notifier = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=RefusingOneTransport(), timing=SendTiming(run_within=given_up)
    )
    outcome = notifier.send(MESSAGE)
    assert not outcome.ok
    assert outcome.delivered
    assert outcome.reached == Reached(count=1, of=2)
    assert (outcome.reason or "").startswith("no mail for number 2 in [email] recipients: ")


def test_a_send_given_up_after_everybody_had_the_mail_went_through() -> None:
    def given_up(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        del within_s
        send()
        return None

    timing = SendTiming(run_within=given_up)
    notifier = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=RecordingTransport(), timing=timing)
    assert notifier.send(MESSAGE) == SendOutcome.sent()


def test_a_connection_that_fails_is_a_failed_outcome() -> None:
    transport = RecordingTransport(failure=ConnectionRefusedError(111, "Connection refused"))
    outcome = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=transport).send(MESSAGE)
    assert not outcome.ok
    assert "Connection refused" in (outcome.reason or "")


def test_the_notifier_is_named_email() -> None:
    assert EmailNotifier(CONFIG, budget_s=BUDGET_S).name == "email"


@pytest.mark.parametrize(
    ("changes", "configured"),
    [
        ({}, True),
        ({"smtphosts": []}, False),
        ({"recipients": []}, False),
        ({"from_address": None}, False),
    ],
    ids=["complete", "no-host", "no-recipient", "no-sender"],
)
def test_email_is_configured_only_with_a_host_a_sender_and_a_recipient(
    changes: dict[str, object], configured: bool
) -> None:
    # What send-email would refuse with a ConfigurationError is "not configured" up front, never a
    # failure on every send.
    assert email_configured(_changed(changes)) is configured


def test_a_notifier_over_an_unconfigured_email_section_is_refused_when_built() -> None:
    with pytest.raises(ValueError, match="not configured"):
        EmailNotifier(EmailConfig(), budget_s=BUDGET_S)


# --- one send, bounded as a whole ---------------------------------------------------------------


class HangingTransport:
    """A relay that never answers: every delivery waits until the test lets it go."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.entered = threading.Event()
        self.entries = 0

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        self.entries += 1
        self.entered.set()
        self.release.wait(JOIN_S * 3)
        raise TimeoutError("timed out")


def _run_to_the_end(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
    """A bounded wait that never gives up, so only the transport's own budget checks act."""
    del within_s
    return send()


def test_a_send_that_does_not_finish_within_its_budget_is_a_failed_outcome() -> None:
    # The production worker: a relay that never answers is given up after the budget, not after
    # smtplib's per-step timeout times the steps of every host and recipient.
    hanging = HangingTransport()
    notifier = EmailNotifier(CONFIG, budget_s=0.05, transport=hanging)
    sending = threading.Thread(target=lambda: outcomes.append(notifier.send(MESSAGE)), daemon=True)
    outcomes: list[SendOutcome] = []
    try:
        sending.start()
        sending.join(JOIN_S)
        assert not sending.is_alive(), "the send waited past its budget"
    finally:
        hanging.release.set()
    assert hanging.entered.is_set()
    assert outcomes == [
        SendOutcome.failed("no SMTP host took the mail within its budget of 0.05 s", may_have_arrived=True)
    ]


#: What a send says while the one before it, abandoned at its budget, still holds its relay.
IN_FLIGHT = SendOutcome.failed(
    "the previous mail is still with its SMTP relay past its budget of 0.05 s: no second one is started while it runs"
)


def test_a_send_while_an_abandoned_one_still_runs_fails_at_once_and_starts_no_other() -> None:
    # Until an abandoned worker has ended it holds its SMTP connection; without this every pass
    # that meets such a relay would start one more of each.
    hanging = HangingTransport()
    notifier = EmailNotifier(CONFIG, budget_s=0.05, transport=hanging)
    try:
        first = notifier.send(MESSAGE)
        assert hanging.entered.wait(JOIN_S)
        second = notifier.send(MESSAGE)
    finally:
        hanging.release.set()
    assert first == SendOutcome.failed("no SMTP host took the mail within its budget of 0.05 s", may_have_arrived=True)
    assert second == IN_FLIGHT
    assert hanging.entries == 1


def test_the_next_send_goes_out_once_the_abandoned_one_has_ended() -> None:
    hanging = HangingTransport()
    notifier = EmailNotifier(CONFIG, budget_s=0.05, transport=hanging)
    notifier.send(MESSAGE)
    assert hanging.entered.wait(JOIN_S)
    hanging.release.set()
    # The abandoned worker ends on its own thread; bounded by this test's clock, not the notifier's.
    deadline = time.monotonic() + JOIN_S
    outcome = notifier.send(MESSAGE)
    while outcome == IN_FLIGHT and time.monotonic() < deadline:
        time.sleep(0.01)
        outcome = notifier.send(MESSAGE)
    assert outcome != IN_FLIGHT, "the abandoned send never gave its place back"
    assert outcome.ok is False
    assert "every SMTP host refused" in (outcome.reason or "")
    assert hanging.entries > 1


def test_a_send_whose_worker_never_started_does_not_block_the_next() -> None:
    transport = RecordingTransport()
    starts = 0

    def first_thread_refused(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        # What run_in_worker raises when the system refuses a new thread: the send never runs.
        nonlocal starts
        starts += 1
        if starts == 1:
            raise RuntimeError("can't start new thread")
        return _run_to_the_end(send, within_s=within_s)

    notifier = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=transport, timing=SendTiming(run_within=first_thread_refused)
    )
    with pytest.raises(RuntimeError, match="can't start new thread"):
        notifier.send(MESSAGE)
    assert notifier.send(MESSAGE) == SendOutcome.sent()
    assert len(transport.sent) == len(CONFIG.recipients)


def test_a_send_that_raises_before_its_worker_starts_does_not_block_the_next() -> None:
    transport = RecordingTransport()
    calls = 0

    def clock_that_fails_once() -> float:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("the clock is gone")
        return 0.0

    notifier = EmailNotifier(
        CONFIG,
        budget_s=BUDGET_S,
        transport=transport,
        timing=SendTiming(run_within=_run_to_the_end, monotonic=clock_that_fails_once),
    )
    with pytest.raises(OSError, match="clock is gone"):
        notifier.send(MESSAGE)
    assert notifier.send(MESSAGE) == SendOutcome.sent()


def test_a_bounded_wait_that_runs_the_send_twice_sends_once() -> None:
    transport = RecordingTransport()

    def twice(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        del within_s
        first = send()
        send()
        return first

    notifier = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=transport, timing=SendTiming(run_within=twice))
    assert notifier.send(MESSAGE) == SendOutcome.sent()
    assert len(transport.sent) == len(CONFIG.recipients)
    assert notifier.send(MESSAGE) == SendOutcome.sent()


def test_a_bounded_wait_that_never_runs_the_send_does_not_block_the_next() -> None:
    transport = RecordingTransport()
    waits = 0

    def gives_up_first_without_running(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        nonlocal waits
        waits += 1
        if waits == 1:
            return None
        return _run_to_the_end(send, within_s=within_s)

    notifier = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=transport, timing=SendTiming(run_within=gives_up_first_without_running)
    )
    assert not notifier.send(MESSAGE).ok
    assert notifier.send(MESSAGE) == SendOutcome.sent()
    assert len(transport.sent) == len(CONFIG.recipients)


def test_a_send_that_starts_only_after_the_caller_gave_up_is_skipped() -> None:
    # A worker scheduled after the bounded wait returned would otherwise get a whole new budget
    # and could deliver long after its pass reported the mail as failed.
    transport = RecordingTransport()
    late: list[Callable[[], SendOutcome]] = []

    def gives_up_before_the_worker_runs(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        del within_s
        late.append(send)
        return None

    notifier = EmailNotifier(
        CONFIG, budget_s=BUDGET_S, transport=transport, timing=SendTiming(run_within=gives_up_before_the_worker_runs)
    )
    assert not notifier.send(MESSAGE).ok
    assert late[0]() == SendOutcome.failed("the send was given up before it started")
    assert transport.sent == []


def test_the_worker_hands_back_what_the_send_raised() -> None:
    def broken() -> SendOutcome:
        raise RuntimeError("a programming error, not a refusal")

    with pytest.raises(RuntimeError, match="programming error"):
        run_in_worker(broken, within_s=JOIN_S)


@dataclass
class SlowRefusingTransport:
    """Refuses every host after moving the clock by that host's delay; records each attempt."""

    clock: ManualMonotonic
    delays: dict[str, float]
    attempts: list[tuple[str, float]] = field(default_factory=lambda: [])
    deadlines: list[tuple[str, float | None]] = field(default_factory=lambda: [])

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        self.attempts.append((host, delivery.timeout))
        self.deadlines.append((host, delivery.deadline))
        self.clock.advance(self.delays[host])
        raise ConnectionRefusedError("refused")


def test_each_host_gets_what_is_left_of_the_budget_and_none_starts_once_it_is_spent() -> None:
    clock = ManualMonotonic()
    transport = SlowRefusingTransport(clock, {"a.example": 50, "b.example": 15, "c.example": 0})
    config = _changed(
        {
            "smtphosts": ["a.example", "b.example", "c.example"],
            "recipients": ["o@example.com"],
        }
    )
    notifier = EmailNotifier(
        config, budget_s=60, transport=transport, timing=SendTiming(run_within=_run_to_the_end, monotonic=clock)
    )
    outcome = notifier.send(MESSAGE)
    # smtplib's 30 s step timeout, then the 10 s left; the third host is refused unasked.
    assert transport.attempts == [("a.example", 30.0), ("b.example", 10.0)]
    assert not outcome.ok
    assert "c.example: TimeoutError: the mail's budget of 60 s is spent" in (outcome.reason or "")


def test_each_host_session_is_cut_at_what_is_left_of_the_budget() -> None:
    # The socket timeout bounds one read; only the session deadline bounds a relay that answers
    # a byte at a time, so it is what ends an abandoned send at its budget.
    clock = ManualMonotonic()
    transport = SlowRefusingTransport(clock, {"a.example": 50, "b.example": 15})
    config = _changed({"smtphosts": ["a.example", "b.example"], "recipients": ["o@example.com"]})
    notifier = EmailNotifier(
        config, budget_s=60, transport=transport, timing=SendTiming(run_within=_run_to_the_end, monotonic=clock)
    )
    notifier.send(MESSAGE)
    assert transport.deadlines == [("a.example", 60.0), ("b.example", 10.0)]


def test_a_send_given_less_than_the_budget_is_held_to_that() -> None:
    clock = ManualMonotonic()
    waited: list[float] = []

    def to_the_end(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        waited.append(within_s)
        return send()

    transport = SlowRefusingTransport(clock, {"a.example": 5})
    config = _changed({"smtphosts": ["a.example"], "recipients": ["o@example.com"]})
    timing = SendTiming(run_within=to_the_end, monotonic=clock)
    notifier = EmailNotifier(config, budget_s=60, transport=transport, timing=timing)
    notifier.send(MESSAGE, within_s=8)
    notifier.send(MESSAGE, within_s=90)
    assert waited == [8, 60]
    assert transport.deadlines == [("a.example", 8), ("a.example", 60)]


@pytest.mark.parametrize(
    ("failure", "unanswered"),
    [
        (TimeoutError("timed out"), True),
        (smtplib.SMTPServerDisconnected("Connection unexpectedly closed"), True),
        (ConnectionResetError(104, "Connection reset by peer"), True),
        (smtplib.SMTPDataError(552, b"content rejected"), False),
        (smtplib.SMTPAuthenticationError(535, b"no"), False),
        (ConnectionRefusedError(111, "Connection refused"), False),
        (socket.gaierror(-2, "Name or service not known"), False),
        (ValueError("no such option"), False),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else str(value),
)
def test_a_failed_send_says_whether_the_mail_may_have_arrived(failure: Exception, unanswered: bool) -> None:
    transport = RecordingTransport(failure=failure)
    outcome = EmailNotifier(CONFIG, budget_s=BUDGET_S, transport=transport).send(MESSAGE)
    assert not outcome.ok
    assert outcome.may_have_arrived is unanswered


#: Seconds between greeting bytes, and how many the relay sends before giving up: 6 s in all,
#: far past the budget below and far inside smtplib's per-read timeout.
GREETING_BYTE_GAP_S = 0.05
GREETING_MAX_BYTES = 120
TRICKLE_BUDGET_S = 0.5
#: One budget plus generous slack for a slow CI host; without the session deadline the abandoned
#: send holds its place for the relay's whole ~6 s.
TRICKLE_BOUND_S = 2.5


@pytest.fixture
def trickling_relay() -> Iterator[int]:
    """An SMTP relay that sends its greeting one byte at a time; yields its port."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(0.2)
    stop = threading.Event()

    def trickle(conn: socket.socket) -> None:
        with conn:
            for byte in (b"220-" + b"a" * GREETING_MAX_BYTES)[:GREETING_MAX_BYTES]:
                if stop.is_set():
                    return
                try:
                    conn.sendall(bytes([byte]))
                except OSError:
                    return
                time.sleep(GREETING_BYTE_GAP_S)

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=trickle, args=(conn,), daemon=True).start()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=2)


def test_a_relay_trickling_its_greeting_frees_the_in_flight_place_after_one_budget(trickling_relay: int) -> None:
    # Through the real SMTP transport: every byte arrives well inside the socket timeout, so only
    # the session deadline ends the abandoned send and lets the next pass try again.
    config = _changed(
        {
            "smtphosts": [f"127.0.0.1:{trickling_relay}"],
            "recipients": ["o@example.com"],
            "smtp_username": None,
            "smtp_password": None,
        }
    )
    # btx_lib_mail looks this host's EHLO name up once per process, before the session deadline
    # starts and beyond its reach; a refused send to a closed port does it before the clock runs.
    closed = socket.create_server(("127.0.0.1", 0))
    closed_port = closed.getsockname()[1]
    closed.close()
    EmailNotifier(_changed({"smtphosts": [f"127.0.0.1:{closed_port}"]}, config), budget_s=JOIN_S).send(MESSAGE)
    notifier = EmailNotifier(config, budget_s=TRICKLE_BUDGET_S)
    started = time.monotonic()
    first = notifier.send(MESSAGE)
    while True:
        attempt_at = time.monotonic()
        second = notifier.send(MESSAGE)
        if "still with its SMTP relay" not in (second.reason or "") or attempt_at - started > JOIN_S:
            break
        time.sleep(0.01)
    # When the send that got in STARTED: it then waits a budget of its own against the relay.
    freed_after = attempt_at - started
    assert not first.ok
    assert "still with its SMTP relay" not in (second.reason or ""), "the abandoned send never gave its place back"
    assert freed_after < TRICKLE_BOUND_S, f"the place came back after {freed_after:.1f} s, budget {TRICKLE_BUDGET_S} s"


def test_the_notifier_states_its_budget() -> None:
    assert EmailNotifier(CONFIG, budget_s=45).budget_s == 45
