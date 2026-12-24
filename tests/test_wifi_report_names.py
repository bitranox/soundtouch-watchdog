"""A speaker's name in the Wi-Fi report, from the stored samples to the mail as a server receives it."""

from __future__ import annotations

from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from typing import IO, TYPE_CHECKING, cast

import pytest
from mail_page import read_page
from wifi_samples import SPEAKER, at, reading, report_of

from soundtouch_watchdog.adapters.email import EmailConfig
from soundtouch_watchdog.adapters.notifiers import EmailNotifier
from soundtouch_watchdog.domain.wifi_report_message import with_wifi_report

if TYPE_CHECKING:
    from email.message import EmailMessage

    from btx_lib_mail.lib_mail import DeliveryOptions

pytestmark = pytest.mark.os_agnostic

CONFIG = EmailConfig(
    smtphosts=["smtp.example.com:587"], from_address="watchdog@example.com", recipients=["owner@example.com"]
)
INVISIBLE = "\u200b"
UNNAMED = "unnamed speaker"


@dataclass
class _Recorder:
    """Takes every mail and keeps it as the server would read it."""

    mails: list[EmailMessage] = field(default_factory=list["EmailMessage"])

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        del host, sender, recipient, delivery
        self.mails.append(BytesParser(policy=policy.default).parsebytes(message.read()))


def _mailed(name: str, device_id: str) -> EmailMessage:
    report = report_of({device_id: [reading(at("08:00"), name=name)]})
    recorder = _Recorder()
    outcome = EmailNotifier(CONFIG, budget_s=60, transport=recorder).send(with_wifi_report(None, report))
    assert outcome.ok, outcome.reason
    [mail] = recorder.mails
    return mail


def _part(mail: EmailMessage, kind: str) -> str:
    part = mail.get_body(preferencelist=(kind,))
    assert part is not None
    return cast("str", part.get_content())


@pytest.mark.parametrize(
    ("name", "device_id", "shown"),
    [
        (INVISIBLE, "F0F0\nBcc: x@example.com", "F0F0Bcc: x@example.com"),
        (INVISIBLE, "F0F0" * 50_000, "F0F0" * 14 + "F..."),
        (INVISIBLE, "\r\n\x1b", UNNAMED),
        ("", SPEAKER, SPEAKER),
        ("  ", " \t", UNNAMED),
        (f" Speaker{INVISIBLE} A\n", SPEAKER, "Speaker A"),
    ],
    ids=["id-with-a-newline", "huge-id", "id-of-control-characters", "no-name", "blanks-only", "name-with-both"],
)
def test_a_speaker_is_shown_by_one_clean_bounded_line_whatever_it_calls_itself(
    name: str, device_id: str, shown: str
) -> None:
    mail = _mailed(name, device_id)
    assert mail["Bcc"] is None
    in_subject = shown if len(shown) <= 24 else shown[:21] + "..."
    assert f": {in_subject} lost 0 slow 0" in mail["Subject"]
    assert shown in _part(mail, "plain").splitlines()
    page = read_page(_part(mail, "html"))
    # Once in the summary, once over its card.
    assert [strong.text for strong in page.all("strong")].count(shown) == 2
    assert len(_part(mail, "html")) < 20_000
