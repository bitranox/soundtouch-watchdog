"""The test-alert command end to end: real CLI, spy notifiers, and the real notifiers on fake transports.

It touches no state: every test that could write there checks the state directory is as it was.
The secret test drives the production notifiers and heartbeat through transports that refuse,
so the reasons on every path are the adapters' real ones.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import smtplib
import socket
from typing import IO, TYPE_CHECKING, Any

import httpx2
import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, state_file
from soundtouch_watchdog.adapters.heartbeat import HttpHeartbeat
from soundtouch_watchdog.adapters.memory.serve import ServeDoubles, SpyHeartbeat, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.adapters.state.settings_file import SettingsFile
from soundtouch_watchdog.composition import AppServices, build_testing, configured_notifiers

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from btx_lib_mail.lib_mail import DeliveryOptions
    from click.testing import CliRunner, Result

    from soundtouch_watchdog.adapters.config.watchdog import HeartbeatSettings, WatchdogSettings
    from soundtouch_watchdog.adapters.email import EmailConfig
    from soundtouch_watchdog.application.ports import Heartbeat, Notifier

NOW = 1_790_519_120
TOKEN = "tk_TOKEN-SENTINEL-4711"
PASSWORD = "PW-SENTINEL-4711"
HEARTBEAT_URL = "https://hc.example/ping/HC-URL-SENTINEL-4711"
SENTINELS = (TOKEN, PASSWORD, "HC-URL-SENTINEL", "hc.example")


def _data(tmp_path: Path, **watchdog: Any) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "alerts": {"site": "home", "timezone": "Europe/Vienna"},
            "state": {"directory": str(tmp_path / "state")},
            **watchdog,
        }
    }


def _factory(
    data: dict[str, Any],
    *,
    notifiers: tuple[Notifier, ...] | None = None,
    heartbeat: SpyHeartbeat | None = None,
    make: Callable[[AppServices], AppServices] | None = None,
) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        doubles = None if heartbeat is None else ServeDoubles(heartbeat=heartbeat)
        services = dataclasses.replace(build_testing(now=NOW, doubles=doubles), get_config=get_config)
        if notifiers is not None:
            picked = notifiers

            def chosen(**_kwargs: Any) -> tuple[Notifier, ...]:
                return picked

            services = dataclasses.replace(services, configured_notifiers=chosen)
        return services if make is None else make(services)

    return build


def _changes(data: dict[str, Any]) -> SettingsFile:
    """The settings changed at run time, beside a state file as serve leaves it."""
    _with_a_state_file(data)
    return SettingsFile(state_file(load_watchdog_settings(data).state), clock=FixedClock(NOW))


def _with_a_state_file(data: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """A state file as serve leaves it; returns the directory's listing to compare against."""
    path = state_file(load_watchdog_settings(data).state)
    store = FileStateStore(path, clock=FixedClock(NOW), create=True)
    with store.lock():
        store.load()
    store.lock_path.unlink(missing_ok=True)
    return _listing(path.parent)


def _listing(directory: Path) -> dict[str, tuple[int, int]]:
    return {entry.name: (entry.stat().st_size, entry.stat().st_mtime_ns) for entry in directory.iterdir()}


def _envelope(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def _errors(result: Result) -> list[str]:
    return [line for line in result.stderr.splitlines() if line.startswith("Error:")]


# --- sending ------------------------------------------------------------------------------------


def test_each_notifier_gets_its_own_labelled_test_message_and_it_exits_0(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path)
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    result = cli_runner.invoke(cli_mod.cli, ["test-alert"], obj=_factory(data, notifiers=(email, ntfy)))
    assert result.exit_code == 0, result.output
    assert [m.subject for m in email.sent] == ["[home] soundtouch-watchdog: TEST message via email"]
    assert [m.subject for m in ntfy.sent] == ["[home] soundtouch-watchdog: TEST message via ntfy"]
    assert email.sent[0].body.startswith(
        f"This is a test message from soundtouch-watchdog on {socket.gethostname()} at 2026-09-27 "
    )
    assert "sent through the ntfy notifier" in ntfy.sent[0].body
    assert result.stdout.splitlines() == [
        "email      sent",
        "ntfy       sent",
        "2 of 2 notifier(s) took the test message",
    ]
    # Runs as any user: it does not even look for the state.
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize(
    ("in_the_files", "changed", "subject"),
    [
        ("de", None, "TESTNACHRICHT über ntfy"),
        ("de", "it", "Messaggio di PROVA tramite ntfy"),
        ("de", "en", "TEST message via ntfy"),
    ],
    ids=["files", "changed", "changed-to-english"],
)
def test_the_test_message_is_in_the_language_serve_writes_in(
    cli_runner: CliRunner, tmp_path: Path, in_the_files: str, changed: str | None, subject: str
) -> None:
    data = _data(tmp_path, messages={"language": in_the_files})
    if changed is not None:
        _changes(data).change("messages.language", changed)
    ntfy = SpyNotifier("ntfy")
    result = cli_runner.invoke(cli_mod.cli, ["test-alert"], obj=_factory(data, notifiers=(ntfy,)))
    assert result.exit_code == 0, result.output
    assert [message.subject for message in ntfy.sent] == [f"[home] soundtouch-watchdog: {subject}"]
    assert result.stderr == ""


def test_changes_this_user_cannot_read_leave_the_language_of_the_files_and_say_so(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path, messages={"language": "de"})
    path = state_file(load_watchdog_settings(data).state)
    path.with_name("settings.json").mkdir(parents=True)
    ntfy = SpyNotifier("ntfy")
    result = cli_runner.invoke(cli_mod.cli, ["test-alert", "--json"], obj=_factory(data, notifiers=(ntfy,)))
    assert result.exit_code == 0, result.output
    assert "TESTNACHRICHT" in ntfy.sent[0].subject
    assert _envelope(result)["ok"] is True
    [line] = result.stderr.splitlines()
    assert line.startswith("Warning: the settings changed at run time could not be read")
    assert "de" in line


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_failing_notifier_exits_1_the_next_is_still_tried_and_the_state_is_untouched(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    data = _data(tmp_path)
    before = _with_a_state_file(data)
    email = SpyNotifier("email", fails_with="every SMTP host refused: smtp.example.com: 535")
    ntfy = SpyNotifier("ntfy")
    args = ["test-alert", "--json"] if as_json else ["test-alert"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(data, notifiers=(email, ntfy)))
    assert result.exit_code == 1, result.output
    assert (len(email.sent), len(ntfy.sent)) == (1, 1)
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["command"], envelope["skipped"]) == (False, "test-alert", [])
        assert envelope["data"] == {
            "notifiers": [
                {"name": "email", "ok": False, "reason": "every SMTP host refused: smtp.example.com: 535"},
                {"name": "ntfy", "ok": True, "reason": None},
            ],
            "heartbeat": None,
        }
    else:
        assert result.stdout.splitlines() == [
            "email      failed: every SMTP host refused: smtp.example.com: 535",
            "ntfy       sent",
            "1 of 2 notifier(s) took the test message",
        ]
    # Neither read nor written: no health recorded, no lock file made.
    assert _listing(state_file(load_watchdog_settings(data).state).parent) == before


def test_a_notifier_that_raises_is_a_failure_named_by_type_alone_and_the_next_is_still_tried(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    def explode(_message: object) -> None:
        raise RuntimeError(f"connect to https://ntfy.example/?auth={TOKEN} failed")

    email, ntfy = SpyNotifier("email", on_send=explode), SpyNotifier("ntfy")
    result = cli_runner.invoke(cli_mod.cli, ["test-alert"], obj=_factory(_data(tmp_path), notifiers=(email, ntfy)))
    assert result.exit_code == 1, result.output
    assert "email      failed: the notifier raised RuntimeError" in result.stdout.splitlines()
    assert len(ntfy.sent) == 1
    assert TOKEN not in result.output


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_notifier_selects_one_notifier(cli_runner: CliRunner, tmp_path: Path, as_json: bool) -> None:
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    args = ["test-alert", "--notifier", "ntfy", *(["--json"] if as_json else [])]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(_data(tmp_path), notifiers=(email, ntfy)))
    assert result.exit_code == 0, result.output
    assert (len(email.sent), len(ntfy.sent)) == (0, 1)
    if as_json:
        assert [n["name"] for n in _envelope(result)["data"]["notifiers"]] == ["ntfy"]


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_notifier_that_is_not_configured_is_refused_with_78_and_nothing_is_sent(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    email = SpyNotifier("email")
    args = ["test-alert", "--notifier", "ntfy", *(["--json"] if as_json else [])]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(_data(tmp_path), notifiers=(email,)))
    assert result.exit_code == 78, result.output
    assert _errors(result) == ["Error: --notifier: no 'ntfy' notifier is configured (configured: email)"]
    assert email.sent == []
    if as_json:
        assert (_envelope(result)["ok"], _envelope(result)["error"]["kind"]) == (False, "config")


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_no_notifier_is_refused_with_78(cli_runner: CliRunner, tmp_path: Path, as_json: bool) -> None:
    args = ["test-alert", "--json"] if as_json else ["test-alert"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(_data(tmp_path)))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "no notifier is configured" in error
    if as_json:
        envelope = _envelope(result)
        assert (envelope["ok"], envelope["command"], envelope["error"]["kind"]) == (False, "test-alert", "config")


def test_it_runs_without_a_service_url(cli_runner: CliRunner, tmp_path: Path) -> None:
    # It talks to the notifiers only: the owner can test them before the site is set up.
    data = {"watchdog": {"ntfy": {"topic": "watchdog-home"}, "state": {"directory": str(tmp_path / "state")}}}
    ntfy = SpyNotifier("ntfy")
    result = cli_runner.invoke(cli_mod.cli, ["test-alert"], obj=_factory(data, notifiers=(ntfy,)))
    assert result.exit_code == 0, result.output
    assert len(ntfy.sent) == 1


def test_an_invalid_configuration_is_refused_with_78_and_a_json_envelope(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, ntfy={"topic": "bad topic with spaces"})
    result = cli_runner.invoke(cli_mod.cli, ["test-alert", "--json"], obj=_factory(data))
    assert result.exit_code == 78, result.output
    assert _envelope(result)["error"]["kind"] == "config"
    assert "watchdog.ntfy.topic" in result.stderr


# --- the heartbeat ------------------------------------------------------------------------------


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_heartbeat_pings_once_and_reports_it(cli_runner: CliRunner, tmp_path: Path, as_json: bool) -> None:
    data = _data(tmp_path, heartbeat={"secret_url": HEARTBEAT_URL})
    spy = SpyHeartbeat()
    args = ["test-alert", "--heartbeat", *(["--json"] if as_json else [])]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(data, notifiers=(SpyNotifier("ntfy"),), heartbeat=spy))
    assert result.exit_code == 0, result.output
    assert spy.beats == 1
    if as_json:
        assert _envelope(result)["data"]["heartbeat"] == {"ok": True, "reason": None}
    else:
        assert "heartbeat  sent" in result.stdout.splitlines()


def test_without_heartbeat_nothing_is_pinged(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, heartbeat={"secret_url": HEARTBEAT_URL})
    spy = SpyHeartbeat()
    result = cli_runner.invoke(
        cli_mod.cli, ["test-alert"], obj=_factory(data, notifiers=(SpyNotifier("ntfy"),), heartbeat=spy)
    )
    assert result.exit_code == 0, result.output
    assert spy.beats == 0


def test_a_failing_heartbeat_exits_1_after_every_notifier_delivered(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, heartbeat={"secret_url": HEARTBEAT_URL})
    spy = SpyHeartbeat(fails_with="the heartbeat URL answered HTTP 404")
    result = cli_runner.invoke(
        cli_mod.cli, ["test-alert", "--heartbeat"], obj=_factory(data, notifiers=(SpyNotifier("ntfy"),), heartbeat=spy)
    )
    assert result.exit_code == 1, result.output
    assert "heartbeat  failed: the heartbeat URL answered HTTP 404" in result.stdout.splitlines()


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_heartbeat_without_a_heartbeat_url_is_refused_with_78_before_anything_is_sent(
    cli_runner: CliRunner, tmp_path: Path, as_json: bool
) -> None:
    ntfy, spy = SpyNotifier("ntfy"), SpyHeartbeat()
    args = ["test-alert", "--heartbeat", *(["--json"] if as_json else [])]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(_data(tmp_path), notifiers=(ntfy,), heartbeat=spy))
    assert result.exit_code == 78, result.output
    assert _errors(result) == [
        "Error: --heartbeat: no heartbeat is configured (watchdog.heartbeat.secret_url is empty)"
    ]
    assert (ntfy.sent, spy.beats) == ([], 0)
    if as_json:
        assert _envelope(result)["error"]["kind"] == "config"


# --- a crash of the command itself --------------------------------------------------------------

#: The text of the crash: what the command must never print, for an exception may quote a secret URL.
CRASH_TEXT = "crashed at https://hc.example/ping/HC-URL-SENTINEL-4711"


def _clock_that_breaks() -> int:
    raise RuntimeError(CRASH_TEXT)


def _crashing(services: AppServices) -> AppServices:
    # Notifier and heartbeat failures are outcomes: only the command's own code can crash it.
    return dataclasses.replace(services, now=_clock_that_breaks)


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_a_crash_of_the_command_itself_exits_2_names_the_type_alone_and_is_logged(
    cli_runner: CliRunner, tmp_path: Path, caplog: pytest.LogCaptureFixture, as_json: bool
) -> None:
    caplog.set_level(logging.DEBUG)
    ntfy = SpyNotifier("ntfy")
    args = ["test-alert", *(["--json"] if as_json else [])]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(_data(tmp_path), notifiers=(ntfy,), make=_crashing))
    assert result.exit_code == 2, result.output
    assert _errors(result) == ["Error: RuntimeError"]
    if as_json:
        assert _envelope(result) == {
            "ok": False,
            "command": "test-alert",
            "error": {
                "kind": "internal",
                "message": "RuntimeError",
                "problems": [{"kind": "internal", "message": "RuntimeError"}],
            },
        }
    else:
        assert result.stdout == ""
    assert "Traceback" not in result.stderr
    (record,) = [record for record in caplog.records if record.getMessage() == "test-alert failed"]
    assert (record.levelno, record.__dict__["error"]) == (logging.ERROR, "RuntimeError")
    logged = "\n".join(record.getMessage() + repr(record.__dict__) for record in caplog.records)
    assert "HC-URL-SENTINEL" not in result.output
    assert "HC-URL-SENTINEL" not in logged


def test_traceback_shows_where_the_command_crashed_but_not_the_exception_text(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    args = ["--traceback", "test-alert", "--json"]
    factory = _factory(_data(tmp_path), notifiers=(SpyNotifier("ntfy"),), make=_crashing)
    result = cli_runner.invoke(cli_mod.cli, args, obj=factory)
    assert result.exit_code == 2, result.output
    assert "Traceback (most recent call last)" in result.stderr
    assert "_clock_that_breaks" in result.stderr
    assert "RuntimeError" in result.stderr
    assert "HC-URL-SENTINEL" not in result.output
    assert _envelope(result)["error"] == {
        "kind": "internal",
        "message": "RuntimeError",
        "problems": [{"kind": "internal", "message": "RuntimeError"}],
    }


# --- secrets ------------------------------------------------------------------------------------


class _RefusingMail:
    """btx_lib_mail's Transport seam: every SMTP host refuses the login."""

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication failed")


def _echoing(status: int) -> httpx2.MockTransport:
    # A hostile server: it echoes the request's URL and token back in its reply.
    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, text=f"{request.url} {request.headers.get('authorization', '')}")

    return httpx2.MockTransport(answer)


def _real_refusing_notifiers(services: AppServices) -> AppServices:
    def refusing(*, email: EmailConfig, settings: WatchdogSettings) -> tuple[Notifier, ...]:
        return configured_notifiers(
            email=email, settings=settings, email_transport=_RefusingMail(), ntfy_transport=lambda: _echoing(401)
        )

    def heartbeat(settings: HeartbeatSettings, /) -> Heartbeat:
        return HttpHeartbeat(settings, transport=lambda: _echoing(500))

    return dataclasses.replace(services, configured_notifiers=refusing, make_heartbeat=heartbeat)


@pytest.mark.parametrize("as_json", [False, True], ids=["table", "json"])
def test_no_token_password_or_heartbeat_url_reaches_the_output_or_the_log_on_a_failure(
    cli_runner: CliRunner, tmp_path: Path, caplog: pytest.LogCaptureFixture, as_json: bool
) -> None:
    caplog.set_level(logging.DEBUG)
    data = {
        "email": {
            "smtp_hosts": ["smtp.example.com:587"],
            "from_address": "watchdog@example.com",
            "recipients": ["owner@example.com"],
            "smtp_username": "watchdog",
            "smtp_password": PASSWORD,
        },
        **_data(
            tmp_path,
            ntfy={"server": "https://ntfy.example", "topic": "watchdog-home", "token": TOKEN},
            heartbeat={"secret_url": HEARTBEAT_URL},
        ),
    }
    args = ["test-alert", "--heartbeat", *(["--json"] if as_json else [])]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(data, make=_real_refusing_notifiers))
    assert result.exit_code == 1, result.output
    lines = result.stdout if as_json else "\n".join(result.stdout.splitlines()[:3])
    assert "every SMTP host refused" in lines
    assert "the ntfy server answered HTTP 401" in lines
    assert "the heartbeat URL answered HTTP 500" in lines
    logged = "\n".join(record.getMessage() + repr(record.__dict__) for record in caplog.records)
    assert "test-alert: 0 of 2 notifier(s) took the test message" in logged
    for secret in SENTINELS:
        assert secret not in result.output
        assert secret not in logged
