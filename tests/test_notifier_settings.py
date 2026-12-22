"""The notifier settings: ``[watchdog.ntfy]`` beside the existing ``[email]``, and which notifiers they make.

``serve`` refuses to start with no notifier (exit 78) and ``test-alert`` sends through each one, so
both ask the composition root the same question: which notifiers does this configuration make?
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pydantic_core
import pytest
from lib_layered_config import REDACTED_PLACEHOLDER
from pydantic import SecretStr, ValidationError

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import (
    NtfySettings,
    Timeouts,
    WatchdogSettings,
    delivery_budget_s,
    load_watchdog_settings,
)
from soundtouch_watchdog.adapters.email import EmailConfig
from soundtouch_watchdog.adapters.notifiers import EmailNotifier, NtfyNotifier
from soundtouch_watchdog.composition import configured_notifiers

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner

    from soundtouch_watchdog.composition import AppServices

TOKEN = "tk_TOKEN-SENTINEL-4711"
EMAIL = EmailConfig(smtphosts=["smtp.example.com:587"], from_address="w@example.com", recipients=["o@example.com"])


def _ntfy(**values: Any) -> NtfySettings:
    return load_watchdog_settings({"watchdog": {"ntfy": values}}).ntfy


def _problems(**values: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        _ntfy(**values)
    return str(refused.value)


def test_ntfy_is_off_until_a_topic_is_set() -> None:
    ntfy = _ntfy()
    assert ntfy.server == "https://ntfy.sh"
    assert ntfy.topic == ""
    assert ntfy.token.get_secret_value() == ""
    assert not ntfy.enabled
    assert _ntfy(topic="watchdog-home").enabled


@pytest.mark.parametrize("topic", ["a", "watchdog_home-1", "A" * 64, "0815"])
def test_a_topic_of_ntfys_characters_is_accepted(topic: str) -> None:
    assert _ntfy(topic=topic).topic == topic


def test_a_number_reaching_the_topic_is_refused_not_rewritten() -> None:
    # A .env/environment 4711 is restored to "4711" by the loader (tests/test_config_text_fields.py);
    # a number from TOML or --set (0x1F, 1_000) has lost its text, so it is refused.
    problems = _problems(topic=4711)
    assert "ntfy.topic" in problems
    assert "write it quoted" in problems


@pytest.mark.parametrize("topic", ["A" * 65, "has space", "slash/topic", "dot.topic", "k\u00fcche", "q?x=1"])
def test_a_topic_outside_ntfys_rules_is_refused_by_its_key(topic: str) -> None:
    assert "ntfy.topic" in _problems(topic=topic)


@pytest.mark.parametrize("server", ["ftp://ntfy.example", "ntfy.example", "https://"])
def test_a_server_that_is_not_an_http_url_is_refused(server: str) -> None:
    assert "ntfy.server" in _problems(server=server, topic="t")


def test_a_server_url_carrying_credentials_is_refused_without_quoting_them() -> None:
    # The token is the one credential, and a URL is shown unredacted by `config`.
    problems = _problems(server="https://user:PW-SENTINEL@ntfy.example", topic="t")
    assert "ntfy.server" in problems
    assert "PW-SENTINEL" not in problems


@pytest.mark.parametrize(
    "server",
    [
        "https://ntfy.example/?auth=AUTH-SENTINEL",
        "https://ntfy.example/base?auth=AUTH-SENTINEL",
        "https://ntfy.example/#AUTH-SENTINEL",
        "https://ntfy.example?",
    ],
    ids=["query", "query-under-a-path", "fragment", "empty-query"],
)
def test_a_server_url_carrying_a_query_or_a_fragment_is_refused_without_quoting_it(server: str) -> None:
    # ntfy's ?auth= form puts the credential in the query, which `config` would show and httpx's
    # request log line would print; the token setting is the one place for it.
    problems = _problems(server=server, topic="t")
    assert "ntfy.server" in problems
    assert "AUTH-SENTINEL" not in problems
    assert "watchdog.ntfy.token" in problems


@pytest.mark.parametrize("server", ["http://ntfy.example\\@evil.example", "https://ntfy.example\\base"])
def test_a_server_url_with_a_backslash_is_refused_for_the_backslash(server: str) -> None:
    # pydantic and the HTTP client read "\" as "/", urllib reads it as text: for the first URL one
    # side sees the host ntfy.example, the other a user "ntfy.example\" at evil.example.
    problems = _problems(server=server, topic="t")
    assert "ntfy.server" in problems
    assert "backslash" in problems
    assert "credentials" not in problems


def test_a_trailing_slash_on_the_server_is_dropped() -> None:
    assert _ntfy(server="https://ntfy.example/base/").server == "https://ntfy.example/base"


def test_the_token_is_a_secret() -> None:
    ntfy = _ntfy(topic="t", token=TOKEN)
    assert ntfy.token.get_secret_value() == TOKEN
    assert TOKEN not in repr(ntfy)


@pytest.mark.parametrize(
    "token", [f"{TOKEN} x", f"{TOKEN}\nx", f"{TOKEN}\u00e4"], ids=["space", "newline", "non-ascii"]
)
def test_a_token_that_cannot_be_an_http_header_value_is_refused_without_quoting_it(token: str) -> None:
    problems = _problems(topic="t", token=token)
    assert "ntfy.token" in problems
    assert "TOKEN-SENTINEL" not in problems


def test_a_token_with_blanks_around_it_is_trimmed() -> None:
    assert _ntfy(topic="t", token=f"  {TOKEN} ").token.get_secret_value() == TOKEN


@pytest.mark.parametrize("timeout_s", [0, -1, 61])
def test_the_ntfy_timeout_is_bounded(timeout_s: float) -> None:
    assert "ntfy.timeout_s" in _problems(topic="t", timeout_s=timeout_s)


def test_config_shows_the_ntfy_token_redacted(
    cli_runner: CliRunner, tmp_path: Path, clear_config_cache: None, production_factory: Callable[[], AppServices]
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"WATCHDOG__NTFY__TOKEN={TOKEN}\nWATCHDOG__NTFY__TOPIC=watchdog-home\n")
    result = cli_runner.invoke(
        cli_mod.cli,
        ["--env-file", str(env_file), "config", "--format", "json", "--section", "watchdog"],
        obj=production_factory,
    )
    assert result.exit_code == 0
    assert "TOKEN-SENTINEL" not in result.stdout
    shown = pydantic_core.from_json(result.stdout)["watchdog"]["ntfy"]
    assert shown["token"] == REDACTED_PLACEHOLDER
    assert shown["topic"] == "watchdog-home"


AUTH_SERVERS = [
    "https://ntfy.example/?auth=AUTH-SENTINEL",
    "https://ntfy.example/#AUTH-SENTINEL",
    "https://user:AUTH-SENTINEL@ntfy.example",
]


@pytest.mark.parametrize("output_format", ["json", "human"])
@pytest.mark.parametrize("server", AUTH_SERVERS, ids=["query", "fragment", "userinfo"])
def test_config_never_shows_a_credential_in_the_ntfy_server_url(
    cli_runner: CliRunner,
    tmp_path: Path,
    *,
    clear_config_cache: None,
    production_factory: Callable[[], AppServices],
    server: str,
    output_format: str,
) -> None:
    # `config` shows the configuration as written, even one the watchdog refuses to run with.
    env_file = tmp_path / ".env"
    env_file.write_text(f"WATCHDOG__NTFY__SERVER={server}\nWATCHDOG__NTFY__TOPIC=watchdog-home\n")
    result = cli_runner.invoke(
        cli_mod.cli,
        ["--env-file", str(env_file), "config", "--format", output_format, "--section", "watchdog"],
        obj=production_factory,
    )
    assert result.exit_code == 0
    assert "AUTH-SENTINEL" not in result.output
    assert "ntfy.example" in result.output
    assert REDACTED_PLACEHOLDER in result.output


def test_config_still_names_the_file_a_hidden_url_came_from(
    cli_runner: CliRunner, tmp_path: Path, clear_config_cache: None, production_factory: Callable[[], AppServices]
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"WATCHDOG__NTFY__SERVER={AUTH_SERVERS[0]}\n")
    # A console wide enough for any temporary path: the
    # provenance comment then stays on the one line above the value, never wrapped.
    result = cli_runner.invoke(
        cli_mod.cli,
        ["--env-file", str(env_file), "config", "--section", "watchdog"],
        obj=production_factory,
        env={"COLUMNS": "4000"},
    )
    lines = result.output.splitlines()
    (at,) = [index for index, line in enumerate(lines) if "ntfy.example" in line]
    assert "layer:dotenv" in lines[at - 1]
    assert str(env_file) in lines[at - 1]


@pytest.mark.parametrize("server", AUTH_SERVERS, ids=["query", "fragment", "userinfo"])
def test_a_command_refusing_the_ntfy_server_url_neither_prints_nor_logs_its_credential(
    cli_runner: CliRunner,
    tmp_path: Path,
    *,
    clear_config_cache: None,
    production_factory: Callable[[], AppServices],
    caplog: pytest.LogCaptureFixture,
    server: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"WATCHDOG__SERVICE_URL=http://192.0.2.10:8000\nWATCHDOG__NTFY__SERVER={server}\nWATCHDOG__NTFY__TOPIC=t\n"
    )
    result = cli_runner.invoke(cli_mod.cli, ["--env-file", str(env_file), "check", "--json"], obj=production_factory)
    assert result.exit_code == 78
    assert "watchdog.ntfy.server" in result.output
    assert "AUTH-SENTINEL" not in result.output
    assert all("AUTH-SENTINEL" not in record.getMessage() + repr(record.__dict__) for record in caplog.records)


# --- which notifiers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("email", "ntfy", "names"),
    [
        (EmailConfig(), NtfySettings(), ()),
        (EMAIL, NtfySettings(), ("email",)),
        (EmailConfig(), NtfySettings(topic="watchdog-home"), ("ntfy",)),
        (EMAIL, NtfySettings(topic="watchdog-home", token=SecretStr(TOKEN)), ("email", "ntfy")),
    ],
    ids=["none", "email", "ntfy", "both"],
)
def test_the_configured_notifiers_are_those_the_settings_complete(
    email: EmailConfig, ntfy: NtfySettings, names: tuple[str, ...]
) -> None:
    notifiers = configured_notifiers(email=email, settings=WatchdogSettings(ntfy=ntfy))
    assert tuple(notifier.name for notifier in notifiers) == names


def test_the_configured_notifiers_are_the_real_adapters() -> None:
    settings = WatchdogSettings(ntfy=NtfySettings(topic="watchdog-home"), timeouts=Timeouts(email_budget_s=45))
    email, ntfy = configured_notifiers(email=EMAIL, settings=settings)
    assert isinstance(email, EmailNotifier)
    assert isinstance(ntfy, NtfyNotifier)
    # Each holds the budget the settings give it, and the settings count the same two budgets.
    assert (email.budget_s, ntfy.budget_s) == (45, settings.ntfy.timeout_s)
    assert delivery_budget_s(settings) == email.budget_s + ntfy.budget_s


def test_an_email_section_without_a_sender_makes_no_email_notifier() -> None:
    # send-email refuses it with a ConfigurationError; a notifier over it would fail every send.
    no_sender = EMAIL.model_copy(update={"from_address": None})
    assert configured_notifiers(email=no_sender, settings=WatchdogSettings()) == ()
