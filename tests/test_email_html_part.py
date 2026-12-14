"""The email notifier's HTML part: beside the text, after it, and never at the cost of the mail.

Driven through btx_lib_mail's Transport seam, which hands over the bytes that would have gone out;
the renderer is the notifier's own ``render_html`` seam, replaced only to make it fail. The failure
test runs the real logging path (``init_logging`` with the shipped ``[lib_log_rich]`` table, the
stdlib bridge, the Rich console on stderr), as ``test_email_traceback_logging.py`` does.
"""

from __future__ import annotations

import logging
import socket
import tomllib
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, cast

import lib_log_rich.runtime
import pytest
from lib_layered_config import Config

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.email import EmailConfig
from soundtouch_watchdog.adapters.logging.setup import init_logging
from soundtouch_watchdog.adapters.notifiers import EmailNotifier
from soundtouch_watchdog.adapters.notifiers.email import html_renderer
from soundtouch_watchdog.application.mail_preview import PreviewContext, worst_case
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.self_report import compose_failing

if TYPE_CHECKING:
    from collections.abc import Iterator
    from email.message import EmailMessage

    from btx_lib_mail.lib_mail import DeliveryOptions

    from soundtouch_watchdog.domain.mail_document import Document

CONFIG = EmailConfig(
    smtphosts=["smtp.example.com:587"], from_address="watchdog@example.com", recipients=["owner@example.com"]
)
_LOGGING_TOML = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "soundtouch_watchdog"
    / "adapters"
    / "config"
    / "defaultconfig.d"
    / "90-logging.toml"
)
#: Shaped like a credential and found nowhere else in the process, so any hit is this leak.
_PASSWORD = "Pw-3e8a51c0d7f2"


@dataclass
class _Recording:
    mails: list[EmailMessage] = field(default_factory=lambda: [])
    raw: list[bytes] = field(default_factory=lambda: [])

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        data = message.read()
        self.raw.append(data)
        self.mails.append(BytesParser(policy=policy.default).parsebytes(data))


class _Recorder(logging.Handler):
    """Keeps every record a logger hands its handlers, as the bridge to lib_log_rich receives it."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def recorded() -> Iterator[_Recorder]:
    recorder = _Recorder()
    package = logging.getLogger("soundtouch_watchdog")
    package.addHandler(recorder)
    try:
        yield recorder
    finally:
        package.removeHandler(recorder)


def _message() -> Message:
    return compose_failing(site="home", consecutive=3, error="OSError: disk full")


def _sent(notifier: EmailNotifier, message: Message, transport: _Recording) -> EmailMessage:
    assert notifier.send(message).ok
    [mail] = transport.mails
    return mail


def test_a_message_with_a_document_goes_as_text_first_then_html() -> None:
    transport = _Recording()
    mail = _sent(EmailNotifier(CONFIG, budget_s=60, transport=transport), _message(), transport)
    assert mail.get_content_type() == "multipart/alternative"
    parts = list(mail.iter_parts())
    assert [part.get_content_type() for part in parts] == ["text/plain", "text/html"]
    assert cast("str", parts[0].get_content()).splitlines() == _message().body.splitlines()
    page = cast("str", parts[1].get_content())
    assert "The last 3 passes failed" in page
    assert f"soundtouch-watchdog {__init__conf__.version} on {socket.gethostname()}." in page


def test_a_message_without_a_document_goes_as_plain_text_alone() -> None:
    transport = _Recording()
    plain = Message(subject="[home] soundtouch-watchdog: 1 alert", body="Site\n  service-down", urgent=True)
    mail = _sent(EmailNotifier(CONFIG, budget_s=60, transport=transport), plain, transport)
    assert mail.get_content_type() == "text/plain"


#: RFC 5322 2.1.1: a line of a message is at most 998 octets, the CRLF not counted.
_LONGEST_LINE = 998


def test_no_line_of_the_mail_is_longer_than_smtp_allows_though_the_page_is_one_line() -> None:
    # The worst case's page: eight speakers' cards on one line of markup, tens of kilobytes long.
    message = worst_case(PreviewContext(site="home", host="pi", now=1_790_519_120, tz=None, account_ending_chars=4))
    assert message.document is not None
    page = html_renderer(host="pi")(message.document)
    assert "\n" not in page
    assert len(page) > 10 * _LONGEST_LINE, "control: the page itself must be far too long for one line"
    transport = _Recording()
    mail = _sent(EmailNotifier(CONFIG, budget_s=60, transport=transport), message, transport)
    assert [part.get_content_type() for part in mail.iter_parts()] == ["text/plain", "text/html"]
    [raw] = transport.raw
    assert max(len(line) for line in raw.splitlines()) <= _LONGEST_LINE


def _start_logging() -> None:
    table: dict[str, Any] = tomllib.loads(_LOGGING_TOML.read_text(encoding="utf-8"))["lib_log_rich"]
    limits = {**table["payload_limits"], "extra_max_value_chars": 16384}
    init_logging(Config({"lib_log_rich": {**table, "payload_limits": limits}}, {}))


def _broken_renderer(_document: Document) -> str:
    raise RuntimeError(f"could not render https://watchdog:{_PASSWORD}@relay.example/page")


def test_a_renderer_that_raises_costs_only_the_html_and_is_logged_scrubbed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], recorded: _Recorder
) -> None:
    monkeypatch.delenv("DEVELOPMENT_MODE", raising=False)
    _start_logging()
    transport = _Recording()
    notifier = EmailNotifier(CONFIG, budget_s=60, transport=transport, render_html=_broken_renderer)

    mail = _sent(notifier, _message(), transport)
    lib_log_rich.runtime.flush()
    console = capsys.readouterr().err

    assert mail.get_content_type() == "text/plain"
    assert cast("str", mail.get_content()).splitlines() == _message().body.splitlines()
    [record] = [r for r in recorded.records if r.getMessage().startswith("the HTML part could not be rendered")]
    assert record.levelno == logging.ERROR
    assert (record.exc_info, record.exc_text) == (None, None)
    traceback_text = record.__dict__["html_traceback"]
    assert traceback_text.rstrip().endswith("RuntimeError: could not render https://relay.example/...")
    assert record.__dict__["error_type"] == "RuntimeError"
    assert "the HTML part could not be rendered" in console, "control: the console must show the error line"
    assert _PASSWORD not in console
    assert _PASSWORD not in traceback_text
