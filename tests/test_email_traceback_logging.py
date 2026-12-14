"""A failed send logs its traceback as a scrubbed field, never as the record's raw ``exc_info``.

lib_log_rich renders a record's ``exc_info`` on every sink (the console under the line, journald's
``MESSAGE``) and its scrubber leaves that text alone, so an exception chain quoting a secret would
reach the operator's terminal and the journal as written. The send paths therefore carry the
traceback the way serve and delivery do: :func:`scrubbed_traceback` in a field of its own, every
URL cut to its host.

Both tests run the real logging path: ``init_logging`` with the shipped ``[lib_log_rich]`` table,
the stdlib bridge, and the Rich console on stderr.
"""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

import click
import lib_log_rich.runtime
import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters.cli.commands.email._common import execute_with_email_error_handling
from soundtouch_watchdog.adapters.email.config import load_email_config_from_dict
from soundtouch_watchdog.adapters.email.transport import DeliveryError, send_email
from soundtouch_watchdog.adapters.logging.setup import init_logging

if TYPE_CHECKING:
    from collections.abc import Iterator

    from btx_lib_mail.lib_mail import DeliveryOptions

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
_PASSWORD = "Pw-7f3c91e0b2d4"
_RELAY_URL = f"smtp://watchdog:{_PASSWORD}@relay.example:587/submission"
_TRACEBACK_HEADER = "Traceback (most recent call last)"


class _Recorder(logging.Handler):
    """Keeps every record a logger hands its handlers, as the bridge to lib_log_rich receives it."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _start_logging(**overrides: object) -> None:
    table: dict[str, Any] = tomllib.loads(_LOGGING_TOML.read_text(encoding="utf-8"))["lib_log_rich"]
    # The shipped 512-character cap keeps a traceback's END, which cuts off its first part, the
    # cause; an operator who raises the cap (CONFIG.md documents it) gets the whole chain, so the
    # tests run with it raised, or a leak in the cause would pass unseen.
    limits = {**table["payload_limits"], "extra_max_value_chars": 16384}
    init_logging(Config({"lib_log_rich": {**table, "payload_limits": limits, **overrides}}, {}))


@pytest.fixture
def recorded() -> Iterator[_Recorder]:
    recorder = _Recorder()
    package = logging.getLogger("soundtouch_watchdog")
    package.addHandler(recorder)
    try:
        yield recorder
    finally:
        package.removeHandler(recorder)


class _UnexpectedError(Exception):
    """Not one of the failures the send commands expect, so it reaches the catch-all branch."""


def _fails_with_a_secret_in_its_cause() -> bool:
    try:
        raise ConnectionError(f"could not reach {_RELAY_URL}")
    except ConnectionError as cause:
        raise _UnexpectedError("the send stopped half way") from cause


def test_an_unexpected_send_error_keeps_a_secret_in_its_cause_off_the_console(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], recorded: _Recorder
) -> None:
    monkeypatch.delenv("DEVELOPMENT_MODE", raising=False)
    _start_logging()

    with click.Context(click.Command("send-email")), pytest.raises(click.exceptions.Exit):
        execute_with_email_error_handling(
            operation=_fails_with_a_secret_in_its_cause, recipients=None, message_type="Email"
        )
    lib_log_rich.runtime.flush()
    console = capsys.readouterr().err

    assert "Unexpected error sending email" in console, "control: the console must show the error line"
    assert _PASSWORD not in console
    assert _TRACEBACK_HEADER not in console
    (record,) = [r for r in recorded.records if r.getMessage() == "Unexpected error sending email"]
    assert (record.exc_info, record.exc_text) == (None, None)
    # The traceback is still logged for whoever debugs it, the cause included, its URL cut to the host.
    traceback_text = record.__dict__["send_traceback"]
    assert "ConnectionError: could not reach smtp://relay.example:587/..." in traceback_text
    assert traceback_text.rstrip().endswith("_UnexpectedError: the send stopped half way")
    assert _PASSWORD not in traceback_text


class _Refusing:
    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        raise ConnectionRefusedError("connection refused")


def test_a_failed_smtp_delivery_logs_its_traceback_as_a_scrubbed_field_at_debug(
    capsys: pytest.CaptureFixture[str], recorded: _Recorder
) -> None:
    _start_logging(console_level="DEBUG")
    config = load_email_config_from_dict({"email": {"smtp_hosts": ["relay.example:587"]}})

    with pytest.raises(DeliveryError):
        send_email(
            config=config,
            recipients="ops@example.com",
            subject="s",
            from_address="watchdog@example.com",
            transport=_Refusing(),
        )
    lib_log_rich.runtime.flush()
    console = capsys.readouterr().err

    # btx_lib_mail's DeliveryError is raised outside any except block, so it chains no cause that
    # could quote a secret; what this guards is that no raw traceback reaches the handlers at all.
    assert "SMTP delivery failed" in console, "control: the console must show the DEBUG line"
    assert _TRACEBACK_HEADER not in console
    (record,) = [r for r in recorded.records if r.getMessage() == "SMTP delivery failed"]
    assert (record.exc_info, record.exc_text) == (None, None)
    traceback_text = record.__dict__["smtp_traceback"]
    assert traceback_text.startswith(_TRACEBACK_HEADER)
    assert "DeliveryError: following recipients failed" in traceback_text
