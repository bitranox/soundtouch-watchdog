"""The email notifier: each message as one mail to the configured recipients, plain text and HTML.

It sends through the existing email adapter (:func:`~..email.transport.send_email`, btx_lib_mail
behind its Transport seam), which already keeps the SMTP password a ``SecretStr``, refuses a
credential smtplib cannot send, and removes from a server's reply the forms the password was sent
in and every address of the send (recipients, sender, login, in any letter case). What this adds
is the notifier's contract: a refusal is a failed outcome, never an exception, and its reason
names the hosts and what they said, but no recipient (one of several that got no mail is named by its
place in the list), since it becomes the detail of a ``notifier-failing`` alert that may go to a
public ntfy topic.

One send is bounded as a whole by ``budget_s`` (``watchdog.timeouts.email_budget_s``).
btx_lib_mail bounds each SMTP step by its socket timeout and nothing more: a relay that answers
every command just inside it holds one mail for minutes, and ``serve`` sends through the next
notifier only after this one returned. So the send runs on a worker thread that is waited for
at most the budget (:func:`run_in_worker`); a send still running then is a failed outcome.
Inside it, every host attempt gets what is left of the budget as its socket timeout and as its
SMTP session deadline, and none starts once the budget is spent. A socket timeout bounds each
read, not a whole reply, so only the session deadline ends a relay that trickles its reply a byte
at a time: btx_lib_mail shuts that session down when the deadline passes, so the abandoned send
ends at about the budget too. Name lookups are the exception, since nothing interrupts them: the
relay's address, and on a process's first send this host's own name for EHLO, which btx_lib_mail
looks up before the session starts. Until the abandoned send has ended, every further send fails
at once without starting another, so a slow relay holds at most one thread and one connection.
An abandoned send may also deliver its mail late: when nobody had it by then, the next pass sends
it again, a duplicate, never a loss.

A message that carries a document goes out as multipart/alternative: the plain text first, the
HTML page second (:mod:`.html_mail`), so a mail app shows the page and falls back to the text. The
text is the message; the page is only a better view of it. So a renderer that raises must not cost
the alert: the mail then goes out as the plain text alone, and the error is logged with its
traceback as a scrubbed field (``html_traceback``, every URL cut to its host), never as the
record's ``exc_info``, which lib_log_rich renders on every sink unscrubbed.
"""

from __future__ import annotations

import contextvars
import dataclasses
import logging
import smtplib
import socket
import threading
import time
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Protocol

from btx_lib_mail.lib_mail import SmtplibTransport

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.domain.errors import DeliveryError
from soundtouch_watchdog.domain.notify import Reached, SendOutcome
from soundtouch_watchdog.domain.text import scrubbed_traceback

from ..email.transport import send_email
from ..http_body import Deadline
from .html_mail import MailFooter, render_html

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import IO

    from btx_lib_mail.lib_mail import DeliveryOptions, Transport

    from soundtouch_watchdog.domain.digest import Message
    from soundtouch_watchdog.domain.mail_document import Document

    from ..email.config import EmailConfig

__all__ = [
    "EmailNotifier",
    "RenderHtml",
    "RunWithin",
    "SendTiming",
    "email_configured",
    "html_renderer",
    "run_in_worker",
]

logger = logging.getLogger(__name__)


class RunWithin(Protocol):
    """Runs one send and waits for it at most ``within_s`` seconds; calls ``send`` at most once."""

    def __call__(self, send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        """``send``'s outcome, or ``None`` when it had not finished within ``within_s``."""
        ...


def run_in_worker(send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
    """The production :class:`RunWithin`: ``send`` on a daemon thread, waited for at most ``within_s``.

    The thread runs in a copy of the caller's context, so its log lines carry the caller's
    bound fields. A send still running at the bound is left to end by itself, however long that
    takes (a daemon: a stopping process never waits for it). What ``send`` raises is raised here.

    Examples:
        >>> run_in_worker(SendOutcome.sent, within_s=5).ok
        True
    """
    finished: list[SendOutcome] = []
    raised: list[Exception] = []
    context = contextvars.copy_context()

    def work() -> None:
        try:
            finished.append(context.run(send))
        except Exception as exc:  # handed to the waiting caller, which raises it
            raised.append(exc)

    worker = threading.Thread(target=work, name="email-send", daemon=True)
    worker.start()
    worker.join(within_s)
    if raised:
        raise raised[0]
    return finished[0] if finished else None


@dataclass(frozen=True, slots=True, kw_only=True)
class SendTiming:
    """How one send is bounded: what runs it and waits for it, and the clock its budget is measured on.

    Attributes:
        run_within: Runs a send and waits for it at most the budget; a test replaces it to drive
            the bound on a manual clock.
        monotonic: The clock the budget is measured on inside the send.
    """

    run_within: RunWithin = run_in_worker
    monotonic: Callable[[], float] = time.monotonic


class RenderHtml(Protocol):
    """Turns a message's document into the HTML part of its mail."""

    def __call__(self, document: Document, /) -> str:
        """The HTML page of ``document``."""
        ...


def html_renderer(*, host: str | None = None) -> RenderHtml:
    """The production :class:`RenderHtml`: :func:`~.html_mail.render_html` with this host's footer.

    Args:
        host: The host name the footer shows; ``None`` asks this host for its name.

    Returns:
        A renderer whose footer names the host, this watchdog's version and the ``email`` switches.

    Examples:
        >>> from soundtouch_watchdog.domain.mail_document import Document, Note, Summary
        >>> page = html_renderer(host="pi")(Document(title="t", summary=Summary(site="h"), blocks=(Note(("x",)),)))
        >>> "on pi." in page
        True
    """
    footer = MailFooter(
        host=socket.gethostname() if host is None else host, version=__init__conf__.version, notifier="email"
    )
    return partial(render_html, footer=footer)


@dataclass(slots=True)
class _Progress:
    """How far one send got, filled as it goes, so a send given up at its budget still says it.

    Attributes:
        reached: The recipients a host took the mail for.
        unanswered: A host attempt ended without an answer, so that host may have taken the mail.
    """

    reached: set[str] = field(default_factory=set[str])
    unanswered: bool = False


class _WithinBudget:
    """A Transport holding every host attempt to what is left of one send's budget; it notes how far the send got."""

    def __init__(self, inner: Transport, *, deadline: Deadline, progress: _Progress) -> None:
        self._inner = inner
        self._deadline = deadline
        self._progress = progress

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        """Deliver through the wrapped transport, its session and each socket step held to what is left.

        Raises:
            TimeoutError: The budget is spent; btx_lib_mail counts it as this host's refusal.
        """
        remaining = self._deadline.remaining()
        if remaining <= 0:
            raise TimeoutError(f"the mail's budget of {self._deadline.seconds:g} s is spent")
        narrowed = dataclasses.replace(delivery, timeout=min(delivery.timeout, remaining), deadline=remaining)
        try:
            self._inner.deliver(host=host, sender=sender, recipient=recipient, message=message, delivery=narrowed)
        except OSError as exc:
            self._progress.unanswered |= _unanswered(exc)
            raise
        self._progress.reached.add(recipient)


def _unanswered(exc: OSError) -> bool:
    """Whether the host may have taken the mail although ``exc`` ended the attempt: it broke off without an answer.

    Examples:
        >>> _unanswered(smtplib.SMTPDataError(552, b"content rejected"))
        False
        >>> _unanswered(ConnectionRefusedError("refused")), _unanswered(socket.gaierror("no such host"))
        (False, False)
        >>> _unanswered(TimeoutError("timed out")), _unanswered(smtplib.SMTPServerDisconnected("closed"))
        (True, True)
    """
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return True
    # Every other SMTP error is the server's own no; the last two never reached a server.
    return not isinstance(exc, (smtplib.SMTPException, ConnectionRefusedError, socket.gaierror))


class _Claim:
    """Taken once: by the send when it starts, or by the caller when the send never started.

    Whoever takes it gives the notifier's in-flight place back, so the place is released exactly
    once whether the worker ran, never ran, or was run twice by a faulty bounded wait.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._taken = False

    def take(self) -> bool:
        """Whether this call took the claim; every later call gets ``False``."""
        with self._guard:
            if self._taken:
                return False
            self._taken = True
            return True


def email_configured(config: EmailConfig) -> bool:
    """Whether ``config`` can send a mail at all: a host, a sender and a recipient.

    ``send_email`` refuses anything less with a ``ConfigurationError``; such a section makes no
    notifier rather than one that fails every send.

    Examples:
        >>> from soundtouch_watchdog.adapters.email import EmailConfig
        >>> email_configured(EmailConfig(smtphosts=["smtp.example.com"], from_address="w@example.com"))
        False
    """
    return bool(config.smtphosts and config.from_address and config.recipients)


class EmailNotifier:
    """Sends each message as a mail to every configured recipient: its plain text, and its HTML when it has a document.

    Args:
        config: The ``[email]`` settings; they must be complete (:func:`email_configured`).
        budget_s: The longest one send takes, every host and recipient together.
        transport: btx_lib_mail's delivery seam; ``None`` sends over SMTP.
        timing: What runs a send and the clock its budget is measured on; ``None`` runs it on a
            worker thread against :func:`time.monotonic`.
        render_html: Turns a message's document into its HTML part; ``None`` uses
            :func:`html_renderer`. A test replaces it to make the renderer fail.

    Raises:
        ValueError: ``config`` names no host, no sender or no recipient.
    """

    def __init__(
        self,
        config: EmailConfig,
        *,
        budget_s: float,
        transport: Transport | None = None,
        timing: SendTiming | None = None,
        render_html: RenderHtml | None = None,
    ) -> None:
        """Keep the settings and the seams."""
        if not email_configured(config):
            raise ValueError("email is not configured: [email] needs smtp_hosts, from_address and recipients")
        self._config = config
        self._budget_s = budget_s
        self._transport = transport
        self._timing = SendTiming() if timing is None else timing
        self._render_html = html_renderer() if render_html is None else render_html
        # Held from the start of a send until its worker ends, which for an abandoned send is
        # after send() returned, or until send() returns when no worker ran: while it is held,
        # no second send starts.
        self._in_flight = threading.Lock()

    @property
    def name(self) -> str:
        """``email``: the name its health and its ``notifier:email`` subject go by."""
        return "email"

    @property
    def budget_s(self) -> float:
        """The longest one :meth:`send` takes: ``watchdog.timeouts.email_budget_s``."""
        return self._budget_s

    def send(self, message: Message, *, within_s: float | None = None) -> SendOutcome:
        """Mail ``message`` within the budget; a refusal or a spent budget is a failed outcome, never an exception.

        A send abandoned at its budget that is still running makes this one fail at once.

        Args:
            message: What to send.
            within_s: The longest it may take when that is less than the budget.
        """
        if not self._in_flight.acquire(blocking=False):
            return SendOutcome.failed(
                f"the previous mail is still with its SMTP relay past its budget of {self._budget_s:g} s: "
                "no second one is started while it runs"
            )
        claim = _Claim()
        progress = _Progress()
        budget_s = self._budget_s if within_s is None else min(self._budget_s, within_s)
        try:
            outcome = self._timing.run_within(
                self._claimed(message, claim, progress, budget_s=budget_s), within_s=budget_s
            )
        finally:
            # Taking the claim here means the send never started: the bounded wait raised (no
            # thread), returned without running it, or gave up before the worker was scheduled.
            # Nothing else will give the place back, and a send that starts after all is skipped.
            if claim.take():
                self._in_flight.release()
        if outcome is None:
            reason = f"no SMTP host took the mail within its budget of {budget_s:g} s"
            return self._failed(reason, progress, may_have_arrived=True)
        return outcome

    def _failed(self, reason: str, progress: _Progress, *, may_have_arrived: bool) -> SendOutcome:
        # Copied first: a send given up at its budget may still be adding to it.
        reached = {recipient.strip().casefold() for recipient in progress.reached.copy()}
        if not reached:
            return SendOutcome.failed(reason, may_have_arrived=may_have_arrived)
        # Counted as btx_lib_mail sends: one mail per address, whatever its letter case.
        listed = [recipient.strip().casefold() for recipient in self._config.recipients]
        missing = [str(place) for place, recipient in enumerate(listed, start=1) if recipient not in reached]
        if not missing:
            return SendOutcome.sent()
        # By its place in the list: the reason may go to a public ntfy topic, so it names no address.
        named = f"no mail for number {', '.join(missing)} in [email] recipients: {reason}"
        return SendOutcome.failed(
            named, reached=Reached(count=len(reached), of=len(set(listed))), may_have_arrived=may_have_arrived
        )

    def _claimed(
        self, message: Message, claim: _Claim, progress: _Progress, *, budget_s: float
    ) -> Callable[[], SendOutcome]:
        """The send, run once by whoever takes ``claim`` first; it gives the in-flight place back when it ends."""

        def send() -> SendOutcome:
            if not claim.take():
                return SendOutcome.failed("the send was given up before it started")
            try:
                deadline = Deadline.after(budget_s, clock=self._timing.monotonic)
                inner = self._transport if self._transport is not None else SmtplibTransport()
                return self._send(message, _WithinBudget(inner, deadline=deadline, progress=progress), progress)
            finally:
                self._in_flight.release()

        return send

    def _send(self, message: Message, transport: Transport, progress: _Progress) -> SendOutcome:
        html = self._html(message)
        try:
            sent = send_email(
                config=self._config, subject=message.subject, body=message.body, body_html=html, transport=transport
            )
        except DeliveryError as exc:
            return self._failed(_refusal(exc), progress, may_have_arrived=progress.unanswered)
        return SendOutcome.sent() if sent else SendOutcome.failed("the mail library reported the send as failed")

    def _html(self, message: Message) -> str:
        """The HTML part of ``message``; ``""`` (the text goes alone) when it has no document or rendering failed."""
        if message.document is None:
            return ""
        try:
            return self._render_html(message.document)
        except Exception as exc:  # the text is the message: no renderer failure may cost the alert
            logger.error(
                "the HTML part could not be rendered; the mail goes out as plain text alone",
                # The exception's text may quote a URL with a secret: it is logged only inside the
                # scrubbed traceback, whose last line names it with every URL cut to its host.
                extra={"error_type": type(exc).__name__, "html_traceback": scrubbed_traceback(exc)},
            )
            return ""


def _refusal(exc: DeliveryError) -> str:
    # The host reasons, never the error's own text: that one names each recipient.
    if exc.host_reasons:
        return "every SMTP host refused: " + "; ".join(exc.host_reasons)
    return "every SMTP host refused"
