"""Sibling commands through the real `main()` entry point.

Same rationale as `test_cli_main_check.py`: `CliRunner.invoke` never exercises `main()`'s
`standalone_mode=False` exception handling, so a bug that only shows up there (a bare
`SystemExit` printed as `SystemExit: N`) needs a test that goes through `main()` itself. `check`
was fixed first (586e1df); this covers the other commands that also raise a bare `SystemExit`.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from lib_layered_config import Config

from soundtouch_watchdog.adapters.cli.main import main
from soundtouch_watchdog.adapters.memory.email import EmailSpy
from soundtouch_watchdog.adapters.memory.site import FakeSite
from soundtouch_watchdog.composition import AppServices, build_testing

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

SERVICE = {"watchdog": {"service_url": "http://192.0.2.10:8000"}}

EMAIL_SERVICE = {
    **SERVICE,
    "email": {"smtp_hosts": ["smtp.test.com:587"], "from_address": "sender@test.com"},
}


def _factory(data: dict[str, Any], **overrides: Any) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        return dataclasses.replace(build_testing(site=FakeSite()), get_config=get_config, **overrides)

    return build


def test_send_email_without_smtp_hosts_exits_78_and_never_prints_systemexit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(
        ["send-email", "--to", "recipient@test.com", "--subject", "Test", "--body", "Hello"],
        services_factory=_factory(SERVICE),
    )
    captured = capsys.readouterr()
    assert exit_code == 78
    assert "No SMTP hosts configured" in captured.err
    assert "SystemExit" not in captured.err


def test_a_config_display_error_never_prints_systemexit(capsys: pytest.CaptureFixture[str]) -> None:
    def raising_display_config(*_args: Any, **_kwargs: Any) -> None:
        raise ValueError("boom")

    exit_code = main(["config"], services_factory=_factory(SERVICE, display_config=raising_display_config))
    captured = capsys.readouterr()
    assert exit_code == 22
    assert "boom" in captured.err
    assert "SystemExit" not in captured.err


def test_send_email_smtp_failure_exits_69_and_reports_the_failure_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failed send-email must report exactly once, run alone or with other tests.

    ``_handle_send_result`` raises ``click.exceptions.Exit`` outside the try block that
    catches ``DeliveryError``/``RuntimeError``, so a clean SMTP failure never re-enters that
    handler and prints "SMTP delivery failed" / "Failed to send email" a second time. That log
    text only ever reaches stderr through a *different*, real delivery exception, so this test
    does not depend on logging having been wired by an earlier test in the run.
    """
    spy = EmailSpy(should_fail=True)
    exit_code = main(
        ["send-email", "--to", "recipient@test.com", "--subject", "Test", "--body", "Hello"],
        services_factory=_factory(EMAIL_SERVICE, send_email=spy.send_email),
    )
    captured = capsys.readouterr()
    assert exit_code == 69
    assert "SMTP delivery failed" not in captured.err
    assert "Failed to send email" not in captured.err


def test_send_notification_smtp_failure_exits_69_and_reports_the_failure_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Same guarantee as the send-email case above, for send-notification."""
    spy = EmailSpy(should_fail=True)
    exit_code = main(
        ["send-notification", "--to", "admin@test.com", "--subject", "Alert", "--message", "System notification"],
        services_factory=_factory(EMAIL_SERVICE, send_notification=spy.send_notification),
    )
    captured = capsys.readouterr()
    assert exit_code == 69
    assert "SMTP delivery failed" not in captured.err
    assert "Failed to send email" not in captured.err
