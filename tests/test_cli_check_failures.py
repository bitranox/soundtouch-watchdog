"""C1 decision 6: every failure of `check` is reported, in `--json` mode as one ok:false envelope.

A failure must never borrow exit 1, which means "findings": a crashed watchdog that reads as a
speaker problem is the alert people learn to ignore. Driven through the real CLI; the failures are
injected at the composition seam (the config source and the site opener), never by patching.
"""

from __future__ import annotations

import dataclasses
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import pydantic_core
from click import get_current_context
from lib_layered_config import Config, ConfigError

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.composition import AppServices, build_testing

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from click.testing import CliRunner

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.site import SiteAccess

SERVICE = {"watchdog": {"service_url": "http://192.0.2.10:8000"}}
BROKEN_TOML = "Invalid TOML in /etc/xdg/soundtouch-watchdog/config.toml: expected a right bracket"


def _with_config(site: FakeSite, data: dict[str, Any]) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(build_testing(site=site), get_config=get_config)


def _unloadable_config() -> Callable[[], AppServices]:
    def get_config(**_kwargs: Any) -> Config:
        raise ConfigError(BROKEN_TOML)

    return lambda: dataclasses.replace(build_testing(), get_config=get_config)


def _crashing_site(site: FakeSite) -> Callable[[], AppServices]:
    @contextmanager
    def open_site(_settings: WatchdogSettings) -> Generator[SiteAccess]:
        raise RuntimeError("boom")
        yield  # pragma: no cover - makes this a generator; never reached

    base = _with_config(site, SERVICE)
    return lambda: dataclasses.replace(base(), open_site=open_site)


def test_an_unloadable_config_file_is_an_envelope_and_exit_78(cli_runner: CliRunner) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_unloadable_config())
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 78
    problems = [{"kind": "config", "message": BROKEN_TOML}]
    error = {"kind": "config", "message": BROKEN_TOML, "problems": problems}
    assert envelope == {"ok": False, "command": "check", "error": error}
    assert f"Error: {BROKEN_TOML}" in result.stderr


def test_an_invalid_setting_is_an_envelope_naming_the_key(cli_runner: CliRunner, home_site: FakeSite) -> None:
    data = {"watchdog": {"service_url": "http://192.0.2.10:8000", "timeout": {"speaker_s": 3}}}
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_with_config(home_site, data))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 78
    assert envelope["ok"] is False
    assert envelope["error"]["kind"] == "config"
    assert "watchdog.timeout" in envelope["error"]["message"]


def test_an_unset_service_url_is_an_envelope_too(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_with_config(home_site, {}))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 78
    assert envelope["error"]["kind"] == "config"
    assert "watchdog.service_url" in envelope["error"]["message"]


def test_a_crash_is_an_envelope_and_exit_2_not_1(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_crashing_site(home_site))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 2
    problems = [{"kind": "internal", "message": "RuntimeError: boom"}]
    error = {"kind": "internal", "message": "RuntimeError: boom", "problems": problems}
    assert envelope == {"ok": False, "command": "check", "error": error}
    assert "Traceback" not in result.stderr


def _exiting_site(site: FakeSite) -> Callable[[], AppServices]:
    @contextmanager
    def open_site(_settings: WatchdogSettings) -> Generator[SiteAccess]:
        get_current_context().exit(78)
        yield  # pragma: no cover - makes this a generator; never reached

    base = _with_config(site, SERVICE)
    return lambda: dataclasses.replace(base(), open_site=open_site)


def test_a_deliberate_exit_under_the_check_is_not_reported_as_a_crash(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    """click's Exit subclasses RuntimeError; the crash handler must let it through untouched."""
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_exiting_site(home_site))
    assert result.exit_code == 78
    assert result.stdout == ""


def test_a_crash_in_table_mode_names_the_error_on_stderr(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_crashing_site(home_site))
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Error: RuntimeError: boom" in result.stderr


def test_traceback_flag_prints_the_traceback_of_a_crash(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["--traceback", "check", "--json"], obj=_crashing_site(home_site))
    assert result.exit_code == 2
    assert "Traceback (most recent call last)" in result.stderr
    assert pydantic_core.from_json(result.stdout)["error"]["message"] == "RuntimeError: boom"
