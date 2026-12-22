"""Every configuration error on the CLI path exits 78 with a one-line message.

The exit-code contract is 0 fine / 1 findings / 2 could not tell / 78 configuration. A rejected
``[lib_log_rich]`` table or ``[email]`` section is a value the owner has to fix, so it is 78 like a
broken file, never the 22 (EINVAL) a ValueError reaching the catch-all would give. Driven through
the real ``main()`` entry point with the production logging and email loaders.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import lib_log_rich.runtime
import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters.cli.config_load import start_logging
from soundtouch_watchdog.adapters.cli.main import main
from soundtouch_watchdog.adapters.email.sender import load_email_config_from_dict, send_email, send_notification
from soundtouch_watchdog.adapters.logging.setup import init_logging
from soundtouch_watchdog.composition import AppServices, build_production, build_testing

if TYPE_CHECKING:
    from collections.abc import Callable

_CONFIG_ERROR = 78
_SEND_EMAIL = ["send-email", "--to", "a@example.com", "--subject", "s", "--body", "b"]
_SEND_NOTIFICATION = ["send-notification", "--to", "a@example.com", "--subject", "s", "--message", "m"]
_EMAIL_READY = {"smtp_hosts": ["smtp.example.com:587"], "from_address": "sender@example.com"}
#: The comma form older docs showed: it reaches lib_log_rich as a string, not a table.
_BAD_LOGGING = {"lib_log_rich": {"scrub_patterns": "password=.+,secret=.+"}}


def _factory(data: dict[str, Any]) -> Callable[[], AppServices]:
    """Testing services with the given configuration and the production loaders and senders."""
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(
        build_testing(),
        get_config=get_config,
        init_logging=init_logging,
        load_email_config_from_dict=load_email_config_from_dict,
        send_email=send_email,
        send_notification=send_notification,
    )


def _error_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("Error:")]


def _assert_one_line_refusal(err: str, *, naming: str) -> None:
    """One ``Error:`` line naming the key, and none of pydantic's multi-line report."""
    lines = _error_lines(err)
    assert len(lines) == 1, err
    assert naming in lines[0]
    assert "validation error for" not in err
    assert "input_value" not in err
    assert "Traceback" not in err


# ======================== a rejected [lib_log_rich] table ========================


@pytest.mark.parametrize("argv", [_SEND_EMAIL, ["config"]], ids=["send-email", "config"])
def test_a_rejected_logging_table_exits_78_naming_the_key(capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    exit_code = main(argv, services_factory=_factory({**_BAD_LOGGING, "email": _EMAIL_READY}))
    captured = capsys.readouterr()

    assert exit_code == _CONFIG_ERROR
    _assert_one_line_refusal(captured.err, naming="lib_log_rich.scrub_patterns")


def test_check_json_reports_a_rejected_logging_table_in_its_envelope(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["check", "--json"], services_factory=_factory(_BAD_LOGGING))
    envelope = json.loads(capsys.readouterr().out)

    assert exit_code == _CONFIG_ERROR
    assert envelope["ok"] is False
    assert envelope["error"]["kind"] == "config"
    assert "lib_log_rich.scrub_patterns" in envelope["error"]["message"]


def test_a_command_that_reads_no_configuration_still_runs_beside_a_rejected_logging_table(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``info`` (like ``config-deploy``, the way a broken file is replaced) must keep working."""
    exit_code = main(["info"], services_factory=_factory(_BAD_LOGGING))

    assert exit_code == 0
    assert "Info for" in capsys.readouterr().out


@pytest.mark.parametrize(("data", "warnings"), [(_BAD_LOGGING, 1), ({}, 0)], ids=["refused", "control"])
def test_a_command_that_reads_no_configuration_warns_once_that_logging_fell_back(
    capsys: pytest.CaptureFixture[str], data: dict[str, Any], warnings: int
) -> None:
    """Nothing else would tell the owner: ``info`` never reads the configuration, so it never
    reports the refusal the way a command that does reports it (exit 78)."""
    exit_code = main(["info"], services_factory=_factory(data))
    captured = capsys.readouterr()
    lines = [line for line in captured.err.splitlines() if line.startswith("Warning:")]

    assert exit_code == 0
    assert len(lines) == warnings, captured.err
    assert all("logging runs on its defaults" in line and "lib_log_rich.scrub_patterns" in line for line in lines)


#: The shipped logging defaults, read as the file the package carries, not through the code under test.
_SHIPPED_LOGGING = Path(__file__).parents[1] / "src/soundtouch_watchdog/adapters/config/defaultconfig.d/90-logging.toml"


def test_the_logging_fallback_still_masks_the_configured_secrets() -> None:
    """A refused ``[lib_log_rich]`` table says nothing about the secrets, and commands that do not
    read the configuration run on and log."""
    secret = "Fake-Pw-91c4e07ab2d6"
    config = Config({**_BAD_LOGGING, "email": {"smtp_password": secret}}, {})
    assert start_logging(build_production(), config, env_file=None), "control: the table is refused"
    logging.getLogger("soundtouch_watchdog.test_fallback").error("refused %s", secret)
    lib_log_rich.runtime.flush()
    dump = lib_log_rich.runtime.dump(dump_format="json")
    assert "refused ***" in dump
    assert secret not in dump


def test_the_logging_fallback_keeps_the_shipped_scrub_patterns() -> None:
    """A refused ``[lib_log_rich]`` table must not also cost the shipped scrubbing: lib_log_rich's
    own defaults lack ``smtp_password``, and the scrubber matches field names exactly."""
    seen: list[Config] = []

    def refuse_the_first(config: Config, *, dotenv_path: str | None = None) -> None:
        seen.append(config)
        if len(seen) == 1:
            raise ValueError("refused")

    services = dataclasses.replace(build_testing(), init_logging=refuse_the_first)
    shipped = tomllib.loads(_SHIPPED_LOGGING.read_text(encoding="utf-8"))["lib_log_rich"]["scrub_patterns"]

    refused = start_logging(services, Config(_BAD_LOGGING, {}), env_file=None)

    assert refused
    assert len(seen) == 2
    assert "smtp_password" in shipped
    assert seen[1].as_dict()["lib_log_rich"]["scrub_patterns"] == shipped


def test_logging_that_cannot_start_even_from_its_defaults_exits_78(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """lib_log_rich's LOG_* variables override every table, so no fallback can start it."""
    monkeypatch.setenv("LOG_CONSOLE_LEVEL", "LOUD")

    exit_code = main(["info"], services_factory=_factory({}))
    captured = capsys.readouterr()

    assert exit_code == _CONFIG_ERROR
    _assert_one_line_refusal(captured.err, naming="LOUD")


# ======================== a rejected or incomplete [email] section ========================


@pytest.mark.parametrize("argv", [_SEND_EMAIL, _SEND_NOTIFICATION], ids=["send-email", "send-notification"])
def test_a_rejected_email_section_exits_78_naming_the_key(capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    exit_code = main(argv, services_factory=_factory({"email": {**_EMAIL_READY, "timeout": -5}}))
    captured = capsys.readouterr()

    assert exit_code == _CONFIG_ERROR
    _assert_one_line_refusal(captured.err, naming="email.timeout: timeout must be positive, got -5.0")
    assert "smtp_timeout" not in captured.err, "the line names the key the file writes, not the model's field"


@pytest.mark.parametrize("argv", [_SEND_EMAIL, _SEND_NOTIFICATION], ids=["send-email", "send-notification"])
def test_a_refused_option_override_exits_22_in_one_line(capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    """The same refusal as a bad ``[email]`` value, reached through an option: an invalid
    argument (22), told in one line like the configuration's, not pydantic's report."""
    exit_code = main([*argv, "--timeout", "-5"], services_factory=_factory({"email": _EMAIL_READY}))
    captured = capsys.readouterr()

    assert exit_code == 22
    _assert_one_line_refusal(captured.err, naming="Invalid option value - email.timeout: timeout must be positive")
    assert "smtp_timeout" not in captured.err, "the line names the key the file writes, not the model's field"
    assert "errors.pydantic.dev" not in captured.err


@pytest.mark.parametrize(
    ("argv", "missing"),
    [
        (["send-email", "--subject", "s", "--body", "b"], "recipients"),
        (["send-notification", "--subject", "s", "--message", "m"], "recipients"),
        (_SEND_EMAIL, "from_address"),
    ],
    ids=["send-email-recipients", "send-notification-recipients", "send-email-from-address"],
)
def test_a_missing_email_setting_with_no_override_exits_78(
    capsys: pytest.CaptureFixture[str], argv: list[str], missing: str
) -> None:
    section: dict[str, Any] = {"smtp_hosts": ["smtp.example.com:587"]}
    if missing == "recipients":
        section["from_address"] = "sender@example.com"

    exit_code = main(argv, services_factory=_factory({"email": section}))
    captured = capsys.readouterr()

    assert exit_code == _CONFIG_ERROR
    assert missing in "\n".join(_error_lines(captured.err))
